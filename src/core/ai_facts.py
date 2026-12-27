"""The facts behind the experimental AI suggestion, and storing its answer.

Collects what ``ai.suggestion`` sends to the model: the coffee, the gear, this
coffee's shots and those of similarly roasted coffees. All of it is the owner's
own data; nothing about the owner is included.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from ai.suggestion import ShotSuggestion, suggest_shot
from database.database import SessionLocal
from database.models import (
    Bean,
    BrewSetup,
    DialInLog,
    Equipment,
    Recommendation,
    as_float,
)

from .engine import ENGINE_VERSION, grinder_caps, machine_caps
from .retrieval import days_off_roast

logger = logging.getLogger("wcda.ai")

MAX_OWN_SHOTS = 20
MAX_SIMILAR_COFFEES = 4
MAX_SIMILAR_SHOTS = 6
# Light..dark is 1..5; a neighbour one level away still grinds alike.
MAX_ROAST_GAP = 1


def _name(item: Equipment) -> str:
    return f"{item.brand} {item.model}"


def _coffee(bean: Bean) -> dict[str, Any]:
    roast_date = bean.roast_date
    return {
        "name": bean.name,
        "roaster": bean.roaster,
        "origin": bean.origin,
        "process": bean.process,
        "roast_level": bean.roast_level,
        "roast_level_1_light_5_dark": bean.roast_level_ord,
        "days_since_roast": (date.today() - roast_date).days if roast_date else None,
    }


def _grinder(item: Equipment) -> dict[str, Any]:
    return {
        "brand": item.brand,
        "model": item.model,
        "burrs": item.burr_type,
        "dial_min": as_float(item.grind_min_clicks),
        "dial_max": as_float(item.grind_max_clicks),
        "dial_step": as_float(item.grind_step_clicks),
        "microns_per_step": as_float(item.grind_um_per_click),
        "finer_direction": item.finer_direction or "lower_is_finer",
    }


def _machine(item: Equipment) -> dict[str, Any]:
    return {
        "brand": item.brand,
        "model": item.model,
        "basket_g": as_float(item.basket_size_g),
        "temperature_adjustable": bool(item.temp_controllable),
        "temp_min_c": as_float(item.temp_min_c),
        "temp_max_c": as_float(item.temp_max_c),
    }


def _shot(log: DialInLog, bean: Bean) -> dict[str, Any]:
    pulled = log.created_at.date()
    return {
        "date": pulled.isoformat(),
        "days_since_roast": days_off_roast(bean.roast_date, pulled),
        "grind": as_float(log.grind_clicks),
        "dose_g": log.dose_g,
        "yield_g": log.yield_g,
        "time_s": log.time_s,
        "preinfusion_s": as_float(log.preinfusion_s),
        "pause_s": as_float(log.pause_s),
        "brew_temp_c": as_float(log.brew_temp_c),
        "taste": log.taste_axis,
        "drying": log.astringent,
        "rating": log.rating,
    }


def _measured(db: Session, owner: str, bean_id: int) -> Any:
    return (
        db.query(DialInLog)
        .filter(
            DialInLog.owner == owner,
            DialInLog.bean_id == bean_id,
            DialInLog.data_quality == "measured",
        )
        .order_by(DialInLog.created_at.desc())
    )


def _similar_coffees(
    db: Session, owner: str, setup: BrewSetup, bean: Bean
) -> list[dict[str, Any]]:
    """Coffees of a similar roast that have been brewed, most useful first.

    Shots from another grinder are included and labelled: their dial numbers do
    not carry over, but the ratio, temperature and taste do. Coffees brewed on
    the active grinder come first, then the closest roast, then the newest.
    """
    if bean.roast_level_ord is None:
        return []
    level = bean.roast_level_ord
    candidates = [
        other
        for other in db.query(Bean).filter(
            Bean.owner == owner,
            Bean.roast_level_ord.between(level - MAX_ROAST_GAP, level + MAX_ROAST_GAP),
        )
        if other.id != bean.id
    ]
    found: list[tuple[bool, int, float, dict[str, Any]]] = []
    for other in candidates:
        shots = _measured(db, owner, other.id)
        here = shots.filter(DialInLog.grinder_id == setup.grinder_id)
        logs = here.limit(MAX_SIMILAR_SHOTS).all()
        on_this_grinder = bool(logs)
        if not logs:
            logs = shots.limit(MAX_SIMILAR_SHOTS).all()
        if logs:
            found.append(
                (
                    not on_this_grinder,
                    abs((other.roast_level_ord or level) - level),
                    -logs[0].created_at.timestamp(),
                    {
                        **_coffee(other),
                        "shots": [
                            {"grinder": _name(log.grinder), **_shot(log, other)}
                            for log in logs
                        ],
                    },
                )
            )
    found.sort(key=lambda item: item[:3])
    return [facts for *_, facts in found[:MAX_SIMILAR_COFFEES]]


def suggestion_facts(
    db: Session, owner: str, setup: BrewSetup, bean: Bean
) -> dict[str, Any]:
    """Everything the model is told, ready for JSON."""
    logs: list[DialInLog] = []
    # A bag scanned but never brewed has no row, and so no shots.
    if bean.id is not None:  # pyright: ignore[reportUnnecessaryComparison]
        logs = _measured(db, owner, bean.id).limit(MAX_OWN_SHOTS).all()
    here = [log for log in logs if log.grinder_id == setup.grinder_id]
    elsewhere = [log for log in logs if log.grinder_id != setup.grinder_id]
    return {
        "coffee": _coffee(bean),
        "grinder": _grinder(setup.grinder),
        "machine": _machine(setup.machine),
        "shots_of_this_coffee": [_shot(log, bean) for log in here],
        "shots_of_this_coffee_on_other_grinders": [
            {"grinder": _name(log.grinder), **_shot(log, bean)} for log in elsewhere
        ],
        "similar_coffees": _similar_coffees(db, owner, setup, bean),
    }


def persist_suggestion(
    db: Session,
    owner: str,
    setup: BrewSetup,
    bean: Bean,
    suggestion: ShotSuggestion,
    model: str,
    *,
    shown: bool = True,
) -> int:
    """Store the proposal so the next shot can be linked to it.

    ``shown`` is False when it was made after the pull and nobody saw it: such a
    proposal can agree with a shot but cannot have influenced it.
    """
    row = Recommendation(
        owner=owner,
        source="ai",
        setup_id=setup.id,
        bean_id=bean.id,
        engine_version=ENGINE_VERSION,
        grind_clicks=suggestion.grind_clicks,
        dose_g=suggestion.dose_g,
        yield_g=suggestion.yield_g,
        brew_temp_c=suggestion.brew_temp_c,
        target_time_s=suggestion.target_time_hi_s,
        inputs_json={
            "target_time_lo_s": suggestion.target_time_lo_s,
            "confidence": suggestion.confidence,
            "shown": shown,
        },
        rationale_text=suggestion.why,
        llm_model=model,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row.id


def record_unseen_suggestion(
    owner: str, setup_id: int, log_id: int, facts: dict[str, Any]
) -> None:
    """Ask the AI about a shot logged without its card, and link the answer.

    Runs after the response, so nobody waits for it. ``facts`` were collected
    before the shot was stored: the model must not be shown the result it is
    being compared on. A failure costs this one comparison and nothing else.
    """
    with SessionLocal() as db:
        try:
            log = db.get(DialInLog, log_id)
            setup = db.get(BrewSetup, setup_id)
            if log is None or setup is None:
                return
            grinder, machine = grinder_caps(setup.grinder), machine_caps(setup.machine)
            db.rollback()  # no transaction held open across the model call
            suggestion, model = suggest_shot(facts, grinder, machine)
            log = db.get(DialInLog, log_id)
            if log is None:
                return
            rec_id = persist_suggestion(
                db, owner, setup, log.bean, suggestion, model, shown=False
            )
            log.ai_recommendation_id = rec_id
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning("no AI proposal stored for shot %s: %s", log_id, exc)
