"""The grinder and machine a user brews with, the equipment library, settings."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session

from database.models import BrewSetup, DialInLog, Equipment, GearLookup, Recommendation

from ..api_schemas import (
    DoseOut,
    DoseSavedOut,
    EquipmentLibraryOut,
    EquipmentSavedOut,
    GearLookupOut,
    GearOut,
    StatusOut,
)
from ..auth import get_owner
from ..db_session import get_db
from ..gear_lookup import (
    LookupRefused,
    gear_lookup_enabled,
    request_lookup,
    serialize_lookup,
)
from ..parsing import as_non_empty_text, is_latin, normalize_label
from ..setups import (
    choose_gear,
    get_active_setup,
    get_default_dose_g,
    serialize_equipment,
    serialize_gear,
    set_default_dose_g,
    visible_equipment,
)
from ..web_schemas import (
    DoseUpdate,
    EquipmentInput,
    GearInput,
    GearLookupInput,
)
from .common import server_error

router = APIRouter()

_CAPABILITY_FIELDS = (
    "grind_min_clicks",
    "grind_max_clicks",
    "grind_step_clicks",
    "grind_um_per_click",
    "finer_direction",
    "burr_type",
    "basket_size_g",
    "temp_min_c",
    "temp_max_c",
    "temp_controllable",
    "spec_source",
)


def _apply_equipment_fields(item: Equipment, body: EquipmentInput) -> None:
    """Copy the form onto the row.

    Capability values are copied only when sent: one left out stays as it was, a
    null takes it back.
    """
    item.type = body.type
    item.brand = as_non_empty_text(body.brand)
    item.model = as_non_empty_text(body.model)
    for field_name in _CAPABILITY_FIELDS:
        if field_name in body.model_fields_set:
            setattr(item, field_name, getattr(body, field_name))


def _same_entry(db: Session, body: EquipmentInput, owner: str) -> Equipment | None:
    """The user's own entry of this name. "Save" tapped twice must not list a
    grinder twice: whichever they pick later would have half the history."""
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(owner))))

    def name(brand: str | None, model: str | None) -> list[str]:
        return f"{brand} {model}".casefold().split()

    mine = db.query(Equipment).filter(
        Equipment.owner == owner, Equipment.type == body.type
    )
    wanted = name(body.brand, body.model)
    return next((e for e in mine if name(e.brand, e.model) == wanted), None)


def _editable_equipment(db: Session, equipment_id: int, owner: str) -> Equipment:
    """An equipment row this user may change, or the reason they may not.

    Everyone can brew with any entry, but an entry's capability data
    bounds every recommendation made on it -- so only whoever added it may
    change it, and the shared baseline entries (no owner) are read-only.
    """
    item = visible_equipment(db, owner).filter(Equipment.id == equipment_id).first()
    if item is None:
        raise HTTPException(status_code=404, detail="Equipment not found")
    if item.owner is None:
        raise HTTPException(
            status_code=403,
            detail="Shared equipment can't be changed. Add your own entry instead.",
        )
    if item.owner != owner:
        raise HTTPException(
            status_code=403,
            detail="Only the person who added this can change it. "
            "Add your own entry instead.",
        )
    return item


def _in_use(
    db: Session, equipment_id: int, *, as_grinder: bool, as_brewer: bool
) -> bool:
    """Whether any setup or shot refers to this entry in the given role(s)."""
    for model in (BrewSetup, DialInLog):
        roles: list[ColumnElement[bool]] = []
        if as_grinder:
            roles.append(model.grinder_id == equipment_id)
        if as_brewer:
            roles.append(model.machine_id == equipment_id)
        if db.query(model.id).filter(or_(*roles)).first() is not None:
            return True
    return False


def _chosen_equipment(
    db: Session, body: GearInput, owner: str
) -> tuple[Equipment, Equipment]:
    grinder = (
        visible_equipment(db, owner)
        .filter(Equipment.id == body.grinder_id, Equipment.type == "grinder")
        .first()
    )
    machine = (
        visible_equipment(db, owner)
        .filter(Equipment.id == body.machine_id, Equipment.type == "espresso_machine")
        .first()
    )
    if grinder is None or machine is None:
        raise HTTPException(status_code=400, detail="Selected equipment not found")
    return grinder, machine


def _drop_unbrewed_pairs(db: Session, equipment_id: int, owner: str) -> None:
    """Remove the user's own pairs with this entry, or say why it has to stay.

    Shots and recommendations keep their pair: it is what makes a click number
    mean anything, and calibration reads shots by it. A recipe for a scanned bag
    that was never brewed is not history. The caller commits.
    """
    uses = or_(
        BrewSetup.grinder_id == equipment_id, BrewSetup.machine_id == equipment_id
    )
    pairs = [
        pair_id
        for (pair_id,) in db.query(BrewSetup.id).filter(uses, BrewSetup.owner == owner)
    ]
    active = get_active_setup(db, owner)
    if active is not None and active.id in pairs:
        raise HTTPException(
            status_code=400, detail="You brew with this now. Choose another first."
        )
    for used in (
        db.query(DialInLog.id).filter(DialInLog.setup_id.in_(pairs)),
        db.query(Recommendation.id).filter(
            Recommendation.setup_id.in_(pairs), Recommendation.bean_id.isnot(None)
        ),
    ):
        if used.first() is not None:
            raise HTTPException(
                status_code=400,
                detail="You have shots logged with this, so it can't be deleted "
                "-- they are what its recommendations are learned from.",
            )
    db.query(Recommendation).filter(Recommendation.setup_id.in_(pairs)).delete(
        synchronize_session=False
    )
    db.query(BrewSetup).filter(BrewSetup.id.in_(pairs)).delete(
        synchronize_session=False
    )


# --- what the user brews with -------------------------------------------------


def _gear_out(setup: BrewSetup | None, owner: str) -> dict[str, Any]:
    return {**serialize_gear(setup, owner), "can_look_up": gear_lookup_enabled()}


@router.get("/api/gear", response_model=GearOut)
def get_gear(
    db: Session = Depends(get_db), owner: str = Depends(get_owner)
) -> dict[str, Any]:
    """The current grinder and machine; null for a user who has not chosen."""
    return _gear_out(get_active_setup(db, owner), owner)


@router.put("/api/gear", response_model=GearOut)
def set_gear(
    body: GearInput,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
) -> dict[str, Any]:
    grinder, machine = _chosen_equipment(db, body, owner)
    try:
        return _gear_out(choose_gear(db, owner, grinder, machine), owner)
    except Exception as exc:
        db.rollback()
        raise server_error(exc, "save your gear") from exc


@router.post("/api/gear/lookup", response_model=GearLookupOut)
def look_up(
    body: GearLookupInput,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
) -> dict[str, Any]:
    """Search for what a product can do, or return what was already found."""
    if not gear_lookup_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    if not normalize_label(body.brand) or not normalize_label(body.model):
        raise HTTPException(status_code=400, detail="Enter the maker and the model.")
    if not is_latin(body.brand + body.model):
        raise HTTPException(
            status_code=400, detail="Write the maker and the model in Latin letters."
        )
    try:
        row = request_lookup(db, owner, body.type, body.brand, body.model)
    except LookupRefused as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    return serialize_lookup(db, row)


@router.get("/api/gear/lookup/{lookup_id}", response_model=GearLookupOut)
def get_lookup(
    lookup_id: int,
    db: Session = Depends(get_db),
    _owner: str = Depends(get_owner),
) -> dict[str, Any]:
    """How a search is going. Anyone's: it says nothing about who asked."""
    row = db.get(GearLookup, lookup_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Search not found")
    return serialize_lookup(db, row)


# --- equipment ---------------------------------------------------------------


@router.get("/api/equipment/library", response_model=EquipmentLibraryOut)
def get_equipment_library(
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
) -> dict[str, list[dict[str, Any]]]:
    items = (
        visible_equipment(db, owner)
        .order_by(Equipment.type.asc(), Equipment.brand.asc(), Equipment.model.asc())
        .all()
    )
    return {
        "grinders": [
            serialize_equipment(item, owner) for item in items if item.type == "grinder"
        ],
        "machines": [
            serialize_equipment(item, owner)
            for item in items
            if item.type == "espresso_machine"
        ],
    }


@router.post("/api/equipment/library", response_model=EquipmentSavedOut)
def create_equipment(
    body: EquipmentInput,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
) -> dict[str, Any]:
    try:
        item = _same_entry(db, body, owner) or Equipment(owner=owner)
        _apply_equipment_fields(item, body)
        db.add(item)
        db.commit()
        db.refresh(item)
    except Exception as exc:
        db.rollback()
        raise server_error(exc, "create equipment") from exc
    return {"status": "created", "equipment": serialize_equipment(item, owner)}


@router.put("/api/equipment/library/{equipment_id}", response_model=EquipmentSavedOut)
def update_equipment(
    equipment_id: int,
    body: EquipmentInput,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
) -> dict[str, Any]:
    item = _editable_equipment(db, equipment_id, owner)
    # A grinder cannot become a brewer while a setup or shot uses it as a
    # grinder, and vice versa.
    becomes_grinder = body.type == "grinder"
    if _in_use(
        db, equipment_id, as_grinder=not becomes_grinder, as_brewer=becomes_grinder
    ):
        raise HTTPException(
            status_code=400,
            detail="Cannot change equipment category while it is referenced",
        )
    try:
        _apply_equipment_fields(item, body)
        db.commit()
        db.refresh(item)
    except Exception as exc:
        db.rollback()
        raise server_error(exc, "update equipment") from exc
    return {"status": "updated", "equipment": serialize_equipment(item, owner)}


@router.delete("/api/equipment/library/{equipment_id}", response_model=StatusOut)
def delete_equipment(
    equipment_id: int,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
) -> dict[str, str]:
    item = _editable_equipment(db, equipment_id, owner)
    try:
        _drop_unbrewed_pairs(db, equipment_id, owner)
        if _in_use(db, equipment_id, as_grinder=True, as_brewer=True):
            raise HTTPException(
                status_code=400, detail="Someone else brews with this. It has to stay."
            )
        db.delete(item)
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        raise server_error(exc, "delete equipment") from exc
    return {"status": "deleted"}


# --- settings ----------------------------------------------------------------


@router.get("/api/settings", response_model=DoseOut)
def get_settings(
    db: Session = Depends(get_db), owner: str = Depends(get_owner)
) -> dict[str, float]:
    return {"dose_g": get_default_dose_g(db, owner)}


@router.put("/api/settings/dose", response_model=DoseSavedOut)
def update_dose(
    body: DoseUpdate,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
) -> dict[str, Any]:
    try:
        set_default_dose_g(db, owner, body.dose_g)
    except Exception as exc:
        db.rollback()
        raise server_error(exc, "update dose") from exc
    return {"status": "updated", "dose_g": body.dose_g}
