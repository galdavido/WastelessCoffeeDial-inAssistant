"""The queue of searches for what a grinder or a machine can do.

A search takes a minute or two and there is one small GPU, so a request only
adds a row and a single thread works them off. A result is kept for everybody:
the next person with the same grinder gets it at once. It is an offer for the
form, never written to the equipment table. Off unless WCDA_GEAR_LOOKUP is set.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import threading
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ai.gear_specs import Kind, look_up_gear, product_key
from ai.web_tools import (
    LookupUnavailable,
    lookup_configured,
    model_lock,
    prepare_model,
    release_model,
)
from database.database import SessionLocal
from database.models import GearLookup

logger = logging.getLogger("wcda.lookup")

# New searches one person may start in a day, and how many may wait in all:
# search engines block an address that asks too much.
DAILY_LIMIT = 10
QUEUE_LIMIT = 20
_DAY = timedelta(days=1)
# A product nobody writes about today is not worth asking for again today. A
# search that broke off is.
_RETRY_EMPTY_AFTER = _DAY
_RETRY_FAILED_AFTER = timedelta(hours=1)
_IDLE_S = 30
# How often a search may be started before it is given up: one that takes the app
# down with it must not do so at every start.
MAX_ATTEMPTS = 2

_wake = threading.Event()


class LookupRefused(Exception):
    """A limit was reached; the message is for the user."""


def gear_lookup_enabled() -> bool:
    on = os.getenv("WCDA_GEAR_LOOKUP", "").strip().lower() in ("1", "true", "on")
    return on and lookup_configured()


def _worth_repeating(row: GearLookup, now: datetime) -> bool:
    if row.finished_at is None or row.result:
        return False
    wait = _RETRY_FAILED_AFTER if row.status == "failed" else _RETRY_EMPTY_AFTER
    return row.finished_at < now - wait


def request_lookup(
    db: Session, owner: str, kind: Kind, brand: str, model: str
) -> GearLookup:
    """The search for this product: an earlier one, or a new one in the queue."""
    # One request at a time, or the limits and the one row per product would
    # depend on who gets there first.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext("gear_lookups"))))
    now = datetime.now(UTC)
    keys = {
        "kind": kind,
        "brand_key": product_key(brand),
        "model_key": product_key(model),
    }
    row = db.scalars(select(GearLookup).filter_by(**keys)).first()
    if row is not None and not _worth_repeating(row, now):
        return row

    waiting = select(func.count()).where(GearLookup.status == "queued")
    if (db.scalar(waiting) or 0) >= QUEUE_LIMIT:
        raise LookupRefused("The search is busy. Try again in a few minutes.")
    today = select(func.count()).where(
        GearLookup.owner == owner, GearLookup.created_at > now - _DAY
    )
    if (db.scalar(today) or 0) >= DAILY_LIMIT:
        raise LookupRefused(
            f"That was {DAILY_LIMIT} searches today. You can go on tomorrow, "
            "or fill it in yourself."
        )
    if row is None:
        row = GearLookup(**keys)
        db.add(row)
    row.owner, row.brand, row.model = owner, brand, model
    row.status, row.result, row.attempts = "queued", None, 0
    row.created_at, row.finished_at = now, None
    db.commit()
    _wake.set()
    return row


def serialize_lookup(db: Session, row: GearLookup) -> dict[str, Any]:
    ahead = 0
    if row.status == "queued":
        ahead = (
            db.scalar(
                select(func.count()).where(
                    GearLookup.status.in_(("queued", "running")),
                    GearLookup.created_at < row.created_at,
                )
            )
            or 0
        )
    return {
        "id": row.id,
        "status": row.status,
        "ahead": ahead,
        "values": [
            {"field": field, **answer} for field, answer in (row.result or {}).items()
        ],
    }


def run_next() -> bool:
    """Do the oldest waiting search. False when there is none."""
    with SessionLocal() as db:
        row = db.scalars(
            select(GearLookup)
            .where(GearLookup.status == "queued")
            .order_by(GearLookup.created_at, GearLookup.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        ).first()
        if row is None:
            return False
        row_id, kind, brand, model = row.id, row.kind, row.brand, row.model
        row.status = "running"
        row.attempts += 1
        db.commit()

    # No transaction is open meanwhile: this takes minutes.
    status, result = "done", dict[str, Any]()
    try:
        prepare_model()
        found = look_up_gear(cast(Kind, kind), brand, model)
        result = {spec: dataclasses.asdict(answer) for spec, answer in found.items()}
    except LookupUnavailable as exc:
        logger.warning("gear lookup failed: %s", exc)
        status = "failed"
    except Exception:
        logger.exception("gear lookup failed")
        status = "failed"
    with SessionLocal() as db:
        db.execute(
            update(GearLookup)
            .where(GearLookup.id == row_id)
            .values(status=status, result=result, finished_at=datetime.now(UTC))
        )
        db.commit()
    return True


def requeue_unfinished() -> None:
    """Take up what was left running, by a stopped process or a lost database.

    Only for the one thread that runs searches, while it runs none.
    """
    left = update(GearLookup).where(GearLookup.status == "running")
    with SessionLocal() as db:
        db.execute(
            left.where(GearLookup.attempts >= MAX_ATTEMPTS).values(
                status="failed", finished_at=datetime.now(UTC)
            )
        )
        db.execute(left.values(status="queued"))
        db.commit()


def _waiting() -> bool:
    with SessionLocal() as db:
        queued = select(GearLookup.id).where(GearLookup.status == "queued").limit(1)
        return db.scalar(queued) is not None


def _work_off(stop: threading.Event) -> None:
    requeue_unfinished()
    if not _waiting():
        return
    with model_lock:
        try:
            while not stop.is_set() and run_next():
                pass
        finally:
            release_model()


def start_gear_lookups() -> threading.Event | None:
    """Work the queue off in a daemon thread; set the returned event to stop."""
    if not gear_lookup_enabled():
        return None
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            _wake.clear()
            try:
                _work_off(stop)
            except Exception:
                logger.exception("the gear lookup queue stumbled")
            _wake.wait(_IDLE_S)

    threading.Thread(target=loop, name="gear-lookup", daemon=True).start()
    logger.info("Gear lookup: on")
    return stop
