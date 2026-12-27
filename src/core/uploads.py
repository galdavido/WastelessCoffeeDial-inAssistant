"""Whose each bag photo is.

The file lives in ``uploads_dir()``; the ``uploads`` row says who took it. A
photo is private to that person, and the row is what lets it be found again to
delete, even when no shot was ever logged from the scan.
"""

from __future__ import annotations

import logging
import os
import tempfile
from functools import cache
from pathlib import Path

from sqlalchemy.orm import Session

from database.models import Upload

logger = logging.getLogger("wcda.uploads")


@cache
def uploads_dir() -> Path | None:
    """Where bag photos are kept, or None when nowhere is writable.

    Resolved once, on first use: LOG_IMAGES_DIR if set, else data/log_images
    in the repo, else a temp directory. The prod container is read-only apart
    from its mounted volume, so this has to cope with a path it cannot create.
    """
    configured = os.getenv("LOG_IMAGES_DIR")
    default = Path(__file__).resolve().parents[2] / "data" / "log_images"
    fallback = Path(tempfile.gettempdir()) / "wcda_log_images"
    for candidate in (Path(configured) if configured else default, fallback):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        except OSError:
            continue
    return None


def record_upload(db: Session, owner: str, image_name: str) -> None:
    db.add(Upload(image_name=image_name, owner=owner))
    db.commit()


def owns_upload(db: Session, owner: str, image_name: str) -> bool:
    return (
        db.query(Upload.image_name)
        .filter(Upload.image_name == image_name, Upload.owner == owner)
        .first()
        is not None
    )


def owned_photos(db: Session, owner: str) -> list[Path]:
    """Where this person's photos should be; one may be missing on disk."""
    folder = uploads_dir()
    if folder is None:
        return []
    names = db.query(Upload.image_name).filter(Upload.owner == owner)
    return [folder / name for (name,) in names.order_by(Upload.image_name)]


def remove_released_photos(db: Session) -> int:
    """Remove the files whose row has no owner any more; how many went.

    Works from the rows alone and never lists the folder, so a file it has no
    row for is safe. A file that will not go keeps its row for the next run.
    """
    folder = uploads_dir()
    if folder is None:
        return 0
    removed = 0
    for upload in db.query(Upload).filter(Upload.owner.is_(None)).all():
        try:
            (folder / os.path.basename(upload.image_name)).unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("could not remove a photo yet: %s", type(exc).__name__)
            continue
        db.delete(upload)
        removed += 1
    db.commit()
    return removed
