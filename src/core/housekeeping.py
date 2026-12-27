"""What accounts mode tidies up at startup and once a day.

Never runs in the other modes, and checks that itself rather than trusting its
caller: the dev instance's photos and history are real.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from database.database import SessionLocal
from database.models import Account, AuthChallenge, AuthSession, DialInLog, Upload

from .account_data import owned_models, purge_owner
from .accounts import OWNER_PREFIX, owner_for
from .auth import auth_mode
from .bug_reports import delete_old_reports, mail_waiting_reports
from .uploads import remove_released_photos

logger = logging.getLogger("wcda.housekeeping")

_EVERY_S = 24 * 3600
_AFTER_DELETION_S = 120
KEEP_CODES = timedelta(hours=24)
KEEP_UNUSED_PHOTOS = timedelta(days=7)


def _purge_leftovers(db: Session) -> None:
    """Rows another device saved while its account was being deleted."""
    owners: set[str] = set()
    for model in owned_models():
        owners.update(
            db.scalars(
                select(model.owner)
                .where(model.owner.startswith(OWNER_PREFIX, autoescape=True))
                .distinct()
            )
        )
    # Read after the owners: an account always exists before its first row.
    living = {owner_for(account_id) for account_id in db.scalars(select(Account.id))}
    for owner in owners - living:
        purge_owner(db, owner)
        db.commit()


def run_housekeeping() -> None:
    if auth_mode() != "accounts":
        return
    now = datetime.now(UTC)
    with SessionLocal() as db:
        db.execute(
            delete(AuthChallenge).where(AuthChallenge.created_at < now - KEEP_CODES)
        )
        db.execute(delete(AuthSession).where(AuthSession.expires_at <= now))
        delete_old_reports(db)
        # Scanned, and no shot ever saved with it.
        in_use = select(DialInLog.id).where(DialInLog.image_path == Upload.image_name)
        db.execute(
            update(Upload)
            .where(Upload.created_at < now - KEEP_UNUSED_PHOTOS, ~in_use.exists())
            .values(owner=None)
            .execution_options(synchronize_session=False)
        )
        db.commit()
        _purge_leftovers(db)
        remove_released_photos(db)
    # Last, so that a mail server that is down holds up nothing else.
    mail_waiting_reports()


def _sweep_quietly() -> None:
    try:
        run_housekeeping()
    except Exception:
        logger.exception("housekeeping failed")


def start_housekeeping() -> threading.Event | None:
    """Run now and every day in a daemon thread; set the event to stop."""
    if auth_mode() != "accounts":
        return None
    stop = threading.Event()

    def loop() -> None:
        while True:
            _sweep_quietly()
            if stop.wait(_EVERY_S):
                return

    threading.Thread(target=loop, name="housekeeping", daemon=True).start()
    return stop


def sweep_soon() -> None:
    """Sweep again shortly after an account is deleted.

    A request that was already running for it, such as a scan, can still save
    something. By then even the slowest has finished.
    """
    timer = threading.Timer(_AFTER_DELETION_S, _sweep_quietly)
    timer.daemon = True
    timer.start()
