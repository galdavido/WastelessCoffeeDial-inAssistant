"""Everything one owner has: as a download, or gone.

Both start from ``owned_models()``, so a table added later is in the download
by itself, and ``tests/test_account_data.py`` fails until it is deleted too.
"""

from __future__ import annotations

import io
import json
import logging
import zipfile
from collections.abc import Iterable, Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database.database import Base
from database.models import (
    Account,
    AppSetting,
    AuthSession,
    Bean,
    BrewSetup,
    BugReport,
    DialInLog,
    Equipment,
    GearLookup,
    Recommendation,
    Upload,
)

from .accounts import owner_for
from .auth_codes import forget_address
from .uploads import remove_released_photos

logger = logging.getLogger("wcda.account")

_CHUNK = 64 * 1024
_DELETE_TRIES = 3


def owned_models() -> list[Any]:
    """Every mapped table whose rows belong to somebody."""
    models = [m.class_ for m in Base.registry.mappers if "owner" in m.columns]
    return sorted(models, key=lambda model: model.__tablename__)


# --- download ----------------------------------------------------------------


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, date):  # a datetime is one too
        return value.isoformat()
    return value


def export_data(db: Session, account: Account) -> dict[str, Any]:
    data: dict[str, Any] = {
        "exported_at": _plain(datetime.now(UTC)),
        "account": {
            "id": account.id,
            "email": account.email,
            "created_at": _plain(account.created_at),
        },
    }
    owner = owner_for(account.id)
    for model in owned_models():
        table = model.__table__
        rows = db.execute(select(table).where(table.c.owner == owner)).mappings()
        data[model.__tablename__] = [
            {name: _plain(value) for name, value in row.items()} for row in rows
        ]
    return data


class _Outbox(io.RawIOBase):
    """Where ZipFile writes and the response takes from, a chunk at a time."""

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[bytes] = []

    def writable(self) -> bool:
        return True

    def write(self, data: Any, /) -> int:
        self._parts.append(bytes(data))
        return len(self._parts[-1])

    def take(self) -> bytes:
        out = b"".join(self._parts)
        self._parts.clear()
        return out


def stream_export(
    data: dict[str, Any], photos: list[Path], screenshots: Iterable[tuple[str, bytes]]
) -> Iterator[bytes]:
    """The ZIP, never whole in memory or on disk: /tmp is a small memory disk."""
    outbox = _Outbox()
    with zipfile.ZipFile(outbox, "w") as archive:
        archive.writestr(
            "data.json",
            json.dumps(data, ensure_ascii=False, indent=2),
            compress_type=zipfile.ZIP_DEFLATED,
        )
        yield outbox.take()
        for path in photos:
            try:
                photo = path.open("rb")
            except OSError:
                logger.warning("a photo is missing from an export")
                continue
            # Stored, not compressed: a photo already is.
            with photo, archive.open(f"photos/{path.name}", "w") as entry:
                while chunk := photo.read(_CHUNK):
                    entry.write(chunk)
                    yield outbox.take()
        for name, image in screenshots:
            archive.writestr(f"reports/{name}", image)
            yield outbox.take()
    yield outbox.take()


# --- deletion ----------------------------------------------------------------


def purge_owner(db: Session, owner: str) -> None:
    """Delete every row this owner has. The caller commits.

    Children first: shots point at recommendations, coffees and setups, and
    setups at equipment. Photos are only released here, since a file cannot
    be part of a transaction; ``remove_released_photos`` finishes the job.
    """
    for model in (
        AppSetting,
        BugReport,
        DialInLog,
        Recommendation,
        Bean,
        BrewSetup,
    ):
        db.execute(delete(model).where(model.owner == owner))
    # Their own setups and shots are gone, so any use left is someone else's.
    # In accounts mode nobody else can pick these, so there should be none.
    used = or_(
        *(
            select(model.id)
            .where(
                or_(
                    model.grinder_id == Equipment.id,
                    model.machine_id == Equipment.id,
                )
            )
            .exists()
            for model in (BrewSetup, DialInLog)
        )
    )
    db.execute(
        delete(Equipment)
        .where(Equipment.owner == owner, ~used)
        .execution_options(synchronize_session=False)
    )
    for model in (Equipment, GearLookup, Upload):
        db.execute(update(model).where(model.owner == owner).values(owner=None))


def delete_account_row(db: Session, account_id: str, email: str) -> None:
    forget_address(db, email)
    db.execute(delete(AuthSession).where(AuthSession.account_id == account_id))
    db.execute(delete(Account).where(Account.id == account_id))


def delete_account(db: Session, account: Account) -> None:
    """All of it in one transaction, then the photo files."""
    account_id, email = account.id, account.email
    for attempt in range(1, _DELETE_TRIES + 1):
        try:
            purge_owner(db, owner_for(account_id))
            delete_account_row(db, account_id, email)
            db.commit()
            break
        except IntegrityError:
            # Another device was saving a shot, which now exists and can be
            # deleted with the rest. Their code is used up, so try again here.
            db.rollback()
            if attempt == _DELETE_TRIES:
                raise
        except Exception:
            db.rollback()
            raise
    # The id alone, for repeating deletions after a backup is restored.
    logger.info("account deleted: %s", account_id)
    try:
        remove_released_photos(db)
    except Exception:
        # The account is gone either way; the daily run tries again.
        db.rollback()
        logger.warning("photos left for the daily run", exc_info=True)
