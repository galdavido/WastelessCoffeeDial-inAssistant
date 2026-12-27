"""What every router shares: paths, the per-request setup, error handling."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import Depends, HTTPException
from sqlalchemy.orm import Session

from database.models import BrewSetup

from ..auth import get_owner
from ..db_session import get_db
from ..setups import get_active_setup

logger = logging.getLogger("wcda.routes")

STATIC_DIR = Path(__file__).resolve().parents[2] / "web" / "static"


def active_setup(
    db: Session = Depends(get_db), owner: str = Depends(get_owner)
) -> BrewSetup:
    """The request's active setup, looked up once however many things need it."""
    setup = get_active_setup(db, owner)
    if setup is None:
        raise HTTPException(
            status_code=409, detail="Choose your grinder and machine first"
        )
    return setup


def server_error(exc: Exception, action: str) -> HTTPException:
    """Log the real error server-side, return a generic message to the client."""
    logger.exception("Error while %s: %s", action, exc)
    return HTTPException(status_code=500, detail=f"Could not {action}.")
