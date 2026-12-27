"""Nightly: fill in the roast level and process a bag did not state.

Only empty fields are ever written, each with the page it came from. A field the
user has corrected is theirs and is not looked up again. Off unless
WCDA_BEAN_LOOKUP is set. By hand: ``python -m core.bean_lookup [--dry-run]``.
"""

from __future__ import annotations

import argparse
import logging
import os
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from ai.web_lookup import (
    FACTS,
    Answer,
    Fact,
    look_up,
)
from ai.web_tools import (
    LookupUnavailable,
    lookup_configured,
    model_lock,
    prepare_model,
    release_model,
)
from database.database import SessionLocal
from database.models import Bean

from .parsing import normalize_label, roast_level_ordinal

logger = logging.getLogger("wcda.lookup")

# A shop may list a new coffee later; asking every night would only annoy the
# search engines.
RETRY_AFTER = timedelta(days=14)
_BLANK = frozenset(("", "unknown", "none", "n a", "ismeretlen"))


def lookup_enabled() -> bool:
    on = os.getenv("WCDA_BEAN_LOOKUP", "").strip().lower() in ("1", "true", "on")
    return on and lookup_configured()


def missing_facts(bean: Bean) -> list[Fact]:
    """The empty fields that may be looked up, never one the user corrected."""
    known: dict[str, Any] = bean.looked_up or {}
    return [
        fact
        for fact in FACTS
        if fact not in known and normalize_label(getattr(bean, fact) or "") in _BLANK
    ]


def note_edit(bean: Bean, before: Mapping[str, str | None]) -> None:
    """Keep a coffee's provenance truthful after the user edits it.

    ``before`` holds the values prior to the edit. A looked-up value the user
    changed becomes theirs; a renamed coffee is worth searching for again.
    """
    stored: dict[str, Any] = bean.looked_up or {}
    changed = {k for k, old in before.items() if getattr(bean, k) != old}
    if touched := changed & stored.keys():
        bean.looked_up = {
            **stored,
            **{fact: {**stored[fact], "corrected": True} for fact in touched},
        }
    if changed & {"roaster", "name"}:
        bean.looked_up_at = None


def sources(bean: Bean) -> dict[str, str]:
    """{field: page} for the values that still are what a page said."""
    stored: dict[str, Any] = bean.looked_up or {}
    return {
        fact: entry["source_url"]
        for fact, entry in stored.items()
        if not entry.get("corrected")
    }


def _store(db: Session, bean_id: int, answers: dict[Fact, Answer]) -> list[Fact]:
    """Write what is still missing; the user may have typed it in meanwhile."""
    bean = db.get(Bean, bean_id, with_for_update=True, populate_existing=True)
    if bean is None:
        return []
    now = datetime.now(UTC)
    filled: list[Fact] = [fact for fact in missing_facts(bean) if fact in answers]
    for fact in filled:
        answer: Answer = answers[fact]
        setattr(bean, fact, answer.value)
        bean.looked_up = {
            **(bean.looked_up or {}),
            fact: {
                "value": answer.value,
                "source_url": answer.source_url,
                "at": now.isoformat(),
            },
        }
    if "roast_level" in filled:
        bean.roast_level_ord = roast_level_ordinal(bean.roast_level)
    bean.looked_up_at = now
    db.commit()
    return filled


def run(
    *,
    dry_run: bool = False,
    everything: bool = False,
    find: Callable[[str, str], dict[Fact, Answer]] = look_up,
    owner: str | None = None,
) -> int:
    """Look up every coffee that is due; returns how many fields were filled."""
    due_before = datetime.now(UTC) - RETRY_AFTER
    with SessionLocal() as db:
        query = db.query(Bean).order_by(Bean.id)
        if owner is not None:
            query = query.filter(Bean.owner == owner)
        due = [
            (bean.id, bean.roaster, bean.name)
            for bean in query
            if missing_facts(bean)
            and (
                everything
                or bean.looked_up_at is None
                or bean.looked_up_at < due_before
            )
        ]
    count = 0
    for bean_id, roaster, name in due:
        # Without both there is no telling whose coffee a page describes.
        if {normalize_label(roaster), normalize_label(name)} & _BLANK:
            continue
        answers = find(roaster, name)
        if dry_run:
            logger.info("%s: would accept %s", name, answers or "nothing")
            continue
        with SessionLocal() as db:
            filled = _store(db, bean_id, answers)
        count += len(filled)
        logger.info("%s: filled %s", name, ", ".join(filled) or "nothing")
    return count


def run_with_model(**options: Any) -> int:
    with model_lock:
        try:
            prepare_model()
            return run(**options)
        finally:
            release_model()


def seconds_until(hour: int, now: datetime) -> float:
    """From ``now`` (local, aware) to the next time the clock shows ``hour``:20."""
    target = now.replace(hour=hour, minute=20, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target.astimezone(UTC) - now.astimezone(UTC)).total_seconds()


def start_nightly() -> threading.Event | None:
    """Run every night in a daemon thread; set the returned event to stop."""
    if not lookup_enabled():
        return None
    hour = int(os.getenv("WCDA_LOOKUP_HOUR", "3")) % 24
    zone = ZoneInfo(os.getenv("WCDA_LOOKUP_TZ", "Europe/Budapest"))
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(seconds_until(hour, datetime.now(zone))):
            try:
                run_with_model()
            except LookupUnavailable as exc:
                logger.warning("bean lookup postponed: %s", exc)
            except Exception:
                logger.exception("bean lookup failed")

    threading.Thread(target=loop, name="bean-lookup", daemon=True).start()
    logger.info("Bean lookup: nightly at %02d:20 %s", hour, zone.key)
    return stop


def cli() -> None:
    parser = argparse.ArgumentParser(prog="python -m core.bean_lookup")
    parser.add_argument("--dry-run", action="store_true", help="write nothing")
    parser.add_argument(
        "--all", action="store_true", help="also coffees tried in the last 14 days"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if not lookup_configured():
        parser.error("set WCDA_SEARXNG_URL and WCDA_OLLAMA_URL")
    print(run_with_model(dry_run=args.dry_run, everything=args.all), "fields filled")


if __name__ == "__main__":
    cli()
