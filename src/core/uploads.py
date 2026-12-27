"""Whose each bag photo is.

The file lives in ``uploads_dir()``; the ``uploads`` row says who took it. A
photo is private to that person, and the row is what lets it be found again to
delete, even when no shot was ever logged from the scan.
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from database.models import Upload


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
