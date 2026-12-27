"""Bug reports from testers: stored first, then mailed to the owner.

Only in accounts mode, and only with ``WCDA_REPORTS_TO`` set. That address is
never shown to anyone; ``WCDA_CONTACT_EMAIL`` is the public one, for people who
cannot sign in. What a report says is never logged.
"""

from __future__ import annotations

import io
import logging
import os
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from PIL import Image, ImageOps
from sqlalchemy import ColumnElement, delete, func, select, true
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from database.database import SessionLocal
from database.models import Account, BugReport, BugReportImage

from .accounts import OWNER_PREFIX
from .auth import auth_mode
from .mailer import MailError, send_report
from .request_id import request_id
from .web_schemas import BugReportInput, ReportDetails

logger = logging.getLogger("wcda.reports")

MAX_SCREENSHOTS = 3
PER_ACCOUNT_DAY = 10
PER_SERVER_DAY = 100
KEEP_REPORTS = timedelta(days=90)

_DAY = timedelta(days=1)
# A JPEG can be unpacked at a fraction of its size; the others cannot.
_MAX_PIXELS_JPEG = 50_000_000
_MAX_PIXELS = 25_000_000
_MAX_SIDE = 2000
# Any fixed number: it makes "count, then insert" one step for the whole server.
_STORE_LOCK = 1_600_017
# This many in a row, and it is the mail server rather than the report.
_GIVE_UP_AFTER = 3
# A small file can unpack to a hundred megabytes, so pictures take turns. One
# thread rather than a lock: each thread that unpacked one would keep some of
# that memory for itself afterwards.
_unpacking = ThreadPoolExecutor(1, thread_name_prefix="screenshots")


class BadScreenshot(Exception):
    """Not a picture we can read."""


class NotYourReport(Exception):
    """The id belongs to a report of someone else."""


class TooManyReports(Exception):
    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"try again in {retry_after_s} s")
        self.retry_after_s = retry_after_s


def reports_to() -> str | None:
    """Where reports are mailed; None means there is no reporting here."""
    if auth_mode() != "accounts":
        return None
    return os.getenv("WCDA_REPORTS_TO", "").strip() or None


def contact_email() -> str | None:
    """The public address for someone who cannot sign in."""
    if auth_mode() != "accounts":
        return None
    return os.getenv("WCDA_CONTACT_EMAIL", "").strip() or None


def warn_if_reports_go_nowhere() -> None:
    if auth_mode() == "accounts" and reports_to() is None:
        logger.warning("WCDA_REPORTS_TO is not set: testers cannot report problems.")


# --- taking one in -----------------------------------------------------------


def clean_screenshot(content: bytes) -> bytes:
    """The same picture as a new JPEG, without what the phone wrote beside it."""
    return _unpacking.submit(_clean, content).result()


def _clean(content: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(content), formats=("JPEG", "PNG", "WEBP")) as opened:
            # Known from the header, before anything is unpacked.
            most = _MAX_PIXELS_JPEG if opened.format == "JPEG" else _MAX_PIXELS
            if opened.width * opened.height > most:
                raise BadScreenshot("too many pixels")
            opened.thumbnail((_MAX_SIDE, _MAX_SIDE))
            upright = ImageOps.exif_transpose(opened).convert("RGBA")
        page = Image.new("RGB", upright.size, "white")
        page.paste(upright, mask=upright)
        out = io.BytesIO()
        page.save(out, "JPEG", quality=85)
    except BadScreenshot:
        raise
    except Exception as exc:  # Pillow raises almost anything on a broken file
        raise BadScreenshot("unreadable") from exc
    return out.getvalue()


class NotStored(Exception):
    """The database refused it."""


def _enforce_limits(db: Session, owner: str, now: datetime) -> None:
    limits: tuple[tuple[ColumnElement[bool], int], ...] = (
        (BugReport.owner == owner, PER_ACCOUNT_DAY),
        (true(), PER_SERVER_DAY),
    )
    for whose, allowed in limits:
        # There is room again once the oldest of the last `allowed` is a day old.
        blocking = db.scalar(
            select(BugReport.created_at)
            .where(whose, BugReport.created_at > now - _DAY)
            .order_by(BugReport.created_at.desc())
            .offset(allowed - 1)
            .limit(1)
        )
        if blocking is not None:
            raise TooManyReports(int((blocking + _DAY - now).total_seconds()) + 1)


def check_room(db: Session, owner: str, report: BugReportInput) -> None:
    """Refuse early, before the screenshots are unpacked. ``store_report``
    decides; this only saves the work."""
    mine = select(BugReport.id).where(
        BugReport.id == str(report.id), BugReport.owner == owner
    )
    if db.scalar(mine) is None:
        _enforce_limits(db, owner, datetime.now(UTC))
    db.rollback()  # hold no connection while a picture waits its turn


def store_report(
    db: Session, owner: str, report: BugReportInput, images: Sequence[bytes]
) -> bool:
    """Store it; False when this very report is here already."""
    report_id = str(report.id)
    try:
        db.execute(select(func.pg_advisory_xact_lock(_STORE_LOCK)))
        stored_for = db.scalar(select(BugReport.owner).where(BugReport.id == report_id))
        if stored_for is not None:
            if stored_for != owner:
                raise NotYourReport(report_id)
            db.rollback()
            return False
        now = datetime.now(UTC)
        _enforce_limits(db, owner, now)
        db.add(
            BugReport(
                id=report_id,
                owner=owner,
                created_at=now,
                text=report.text,
                details_json=report.details.model_dump_json(),
            )
        )
        db.flush()
        for position, image in enumerate(images, start=1):
            db.add(BugReportImage(report_id=report_id, position=position, image=image))
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        # The type only: the text quotes the row, and so the report.
        logger.error("[%s] report not stored: %s", request_id(), type(exc).__name__)
        raise NotStored from exc
    except Exception:
        db.rollback()
        raise
    return True


# --- mailing it --------------------------------------------------------------


def _describe(details: ReportDetails, received: datetime) -> str:
    """The details as lines a person can read on a phone."""
    lines = [f"Received: {received.astimezone(UTC):%Y-%m-%d %H:%M} UTC"]
    lines += [
        f"{name.replace('_', ' ').capitalize()}: {'-' if value is None else value}"
        for name, value in details.model_dump(exclude={"events"}).items()
    ]
    lines.append("Before it (UTC):")
    for event in details.events:
        at = event.at.astimezone(UTC) if event.at.tzinfo else event.at
        lines.append(f"  {at:%Y-%m-%d %H:%M:%S} {event.kind}: {event.text}")
    return "\n".join(lines)


def _images(db: Session, report_id: str) -> list[bytes]:
    return list(
        db.scalars(
            select(BugReportImage.image)
            .where(BugReportImage.report_id == report_id)
            .order_by(BugReportImage.position)
        )
    )


def mail_report(report_id: str) -> bool:
    """Mail it unless that is done already; False when it did not work."""
    to = reports_to()
    if to is None:
        return True
    with SessionLocal() as db:
        # Held until it is sent, so the daily run and the request that stored
        # it cannot both mail it.
        report = db.scalar(
            select(BugReport)
            .where(BugReport.id == report_id, BugReport.mailed_at.is_(None))
            .with_for_update(skip_locked=True)
        )
        if report is None:
            return True
        account = db.get(Account, report.owner.removeprefix(OWNER_PREFIX))
        if account is None:
            return True  # deleted since; the daily run removes the row
        try:
            send_report(
                to=to,
                reply_to=account.email,
                text=report.text,
                details=_describe(
                    ReportDetails.model_validate_json(report.details_json),
                    report.created_at,
                ),
                images=_images(db, report_id),
                report_id=report_id,
            )
        except MailError:
            return False  # the mailer has logged it
        except Exception as exc:
            # The type only: the text could quote the report.
            logger.warning("report %s not mailed: %s", report_id, type(exc).__name__)
            return False
        report.mailed_at = datetime.now(UTC)
        db.commit()
    return True


def mail_waiting_reports() -> None:
    with SessionLocal() as db:
        waiting = db.scalars(
            select(BugReport.id)
            .where(BugReport.mailed_at.is_(None))
            # Newest first: old ones may be there because they are always refused.
            .order_by(BugReport.created_at.desc())
        ).all()
    failures = 0
    for report_id in waiting:
        failures = 0 if mail_report(report_id) else failures + 1
        if failures == _GIVE_UP_AFTER:
            return


# --- afterwards --------------------------------------------------------------


def delete_old_reports(db: Session) -> None:
    """The caller commits. The screenshots go with their report."""
    db.execute(
        delete(BugReport).where(BugReport.created_at < datetime.now(UTC) - KEEP_REPORTS)
    )


def export_screenshots(owner: str) -> Iterator[tuple[str, bytes]]:
    """Each screenshot with its file name, one in memory at a time."""
    with SessionLocal() as db:
        keys = db.execute(
            select(BugReportImage.report_id, BugReportImage.position)
            .join(BugReport)
            .where(BugReport.owner == owner)
            .order_by(BugReport.created_at, BugReportImage.position)
        ).all()
    for report_id, position in keys:
        with SessionLocal() as db:
            image = db.scalar(
                select(BugReportImage.image).where(
                    BugReportImage.report_id == report_id,
                    BugReportImage.position == position,
                )
            )
        if image is not None:
            yield f"{report_id}-{position}.jpg", image
