"""Per-user settings, and the gear a user brews with.

A BrewSetup row is one grinder with one machine. Users never see it: they choose
the two, and what the engine learns stays with the pair, so it is there again
when they switch back.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Query, Session

from database.models import AppSetting, BrewSetup, DialInLog, Equipment, as_float

from .auth import auth_mode

DEFAULT_DOSE_G = 16.0


def get_default_dose_g(db: Any, owner: str) -> float:
    """The user's stored default dose, or 16 g."""
    try:
        dose = float(get_setting(db, owner, "default_dose_g") or DEFAULT_DOSE_G)
    except ValueError:
        return DEFAULT_DOSE_G
    return dose if dose > 0 else DEFAULT_DOSE_G


def set_default_dose_g(db: Any, owner: str, dose: float) -> None:
    set_setting(db, owner, "default_dose_g", str(dose))


def visible_equipment(db: Session, owner: str) -> Query[Equipment]:
    """The entries this user may see and brew with.

    Friends share one catalogue. Strangers do not: an entry is free text, and
    nobody moderates it.
    """
    query = db.query(Equipment)
    if auth_mode() == "accounts":
        query = query.filter(or_(Equipment.owner.is_(None), Equipment.owner == owner))
    return query


def serialize_equipment(item: Equipment, owner: str | None = None) -> dict[str, Any]:
    return {
        "id": item.id,
        "type": item.type,
        "brand": item.brand,
        "model": item.model,
        # Only whoever added an entry may change it; shared ones are read-only.
        "shared": item.owner is None,
        "editable": owner is not None and item.owner == owner,
        # Capability data. Nulls are meaningful: where these are unknown the
        # engine abstains rather than guessing, so the UI shows them as gaps
        # worth filling rather than hiding them.
        "grind_min_clicks": as_float(item.grind_min_clicks),
        "grind_max_clicks": as_float(item.grind_max_clicks),
        "grind_step_clicks": as_float(item.grind_step_clicks),
        "grind_um_per_click": as_float(item.grind_um_per_click),
        "finer_direction": item.finer_direction,
        "burr_type": item.burr_type,
        "basket_size_g": as_float(item.basket_size_g),
        "temp_min_c": as_float(item.temp_min_c),
        "temp_max_c": as_float(item.temp_max_c),
        "temp_controllable": bool(item.temp_controllable),
        "spec_source": item.spec_source,
    }


def get_setting(db: Any, owner: str, key: str) -> str | None:
    setting = (
        db.query(AppSetting)
        .filter(AppSetting.owner == owner, AppSetting.key == key)
        .first()
    )
    return setting.value if setting else None


def set_setting(db: Any, owner: str, key: str, value: str) -> None:
    setting = (
        db.query(AppSetting)
        .filter(AppSetting.owner == owner, AppSetting.key == key)
        .first()
    )
    if setting:
        setting.value = value
    else:
        db.add(AppSetting(owner=owner, key=key, value=value))
    db.commit()


def get_active_setup(db: Session, owner: str) -> BrewSetup | None:
    """The pair recipes are computed for and new shots are logged on.

    The one chosen in the app, else the user's oldest; None for someone who has
    not said what they brew with. Guessing for them would hand them recipes for
    somebody else's grinder.
    """
    mine = db.query(BrewSetup).filter(BrewSetup.owner == owner)
    chosen = get_setting(db, owner, "active_setup_id")
    if chosen and chosen.isdigit():
        setup = mine.filter(BrewSetup.id == int(chosen)).first()
        if setup is not None:
            return setup
    return mine.order_by(BrewSetup.id.asc()).first()


def choose_gear(
    db: Session, owner: str, grinder: Equipment, machine: Equipment
) -> BrewSetup:
    """Make this pair the active one, with whatever was learned on it before."""
    # One choice at a time per user: two at once would each create the pair, and
    # the shots after them would be split between the two.
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(owner))))
    shots = (
        select(func.count(DialInLog.id))
        .where(DialInLog.setup_id == BrewSetup.id)
        .correlate(BrewSetup)
        .scalar_subquery()
    )
    setup = (
        db.query(BrewSetup)
        .filter(
            BrewSetup.owner == owner,
            BrewSetup.grinder_id == grinder.id,
            BrewSetup.machine_id == machine.id,
        )
        .order_by(shots.desc(), BrewSetup.id.asc())
        .first()
    )
    if setup is None:
        setup = BrewSetup(
            owner=owner,
            name=f"{grinder.brand} {grinder.model} + {machine.brand} {machine.model}",
            grinder_id=grinder.id,
            machine_id=machine.id,
        )
        db.add(setup)
        db.flush()
    set_setting(db, owner, "active_setup_id", str(setup.id))
    return setup


def serialize_gear(setup: BrewSetup | None, owner: str) -> dict[str, Any]:
    return {
        "grinder": serialize_equipment(setup.grinder, owner) if setup else None,
        "machine": serialize_equipment(setup.machine, owner) if setup else None,
    }
