"""Scan a bag, get a recipe, log the shot you pulled."""

from __future__ import annotations

import logging
import os
import uuid
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ai.suggestion import SuggestionError, suggest_shot, suggestion_enabled
from ai.vision import VisionError, analyze_coffee_bag
from database.models import Bean, BrewSetup, as_float

from ..ai_budget import allow
from ..ai_facts import (
    persist_suggestion,
    record_unseen_suggestion,
    suggestion_facts,
)
from ..api_schemas import (
    AiSuggestionOut,
    BeanSavedOut,
    FitOut,
    RecommendationOut,
    ScanOut,
)
from ..auth import get_owner
from ..beans import (
    bean_coffee_data,
    is_unnamed,
    match_bean,
    starting_dose_for_roast,
    transient_bean,
)
from ..db_session import get_db
from ..engine import (
    grinder_caps,
    machine_caps,
    persist_recommendation,
    recommend,
    serialize_fit,
    serialize_result,
)
from ..parsing import parse_roast_date
from ..pictures import clean_jpeg
from ..request_id import request_id
from ..setups import get_default_dose_g
from ..shots import known_bean, save_shot
from ..uploads import owns_upload, record_upload, uploads_dir
from ..web_schemas import AiSuggestionRequest, FeedbackRequest, RecommendationRequest
from .common import active_setup, server_error

logger = logging.getLogger("wcda.routes")

router = APIRouter()

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
# The kept photo is for looking at on a phone.
_KEPT_PHOTO_SIDE = 2000
# What Pillow can decode as installed. HEIC/HEIF used to be listed here too,
# but with no HEIF plugin every such upload failed at decode; phones convert
# HEIC to JPEG for a web upload anyway.
_ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
_BY_HAND = "or tap the pencil on Home to enter the coffee by hand."


def _basket_g(setup: BrewSetup | None) -> float | None:
    """The active brewer's basket, which the starting dose is a fill of."""
    machine = setup.machine if setup else None
    return as_float(machine.basket_size_g) if machine else None


def _recommend(
    db: Session,
    owner: str,
    setup: BrewSetup,
    coffee_data: dict[str, Any],
    bean: Bean | None = None,
    dose_g: float | None = None,
    explain: bool = True,
) -> dict[str, Any]:
    """Run the engine and shape the response both recipe routes return.

    The numbers are in `recipe` and the prose in `rationale`, kept apart so
    nothing ever parses a number back out of generated text.

    `bean` is passed when the caller already has the real row; otherwise one
    is found, or stood in for, from coffee_data. `dose_g` is a dose the user
    explicitly asked for. Without one the engine picks: this coffee's last
    dose, or a roast-aware starting dose for a coffee with no shots. Either
    way coffee_data comes back carrying the dose the recipe is for, so the
    dose field on screen always matches the recipe under it -- and the
    coffee's id whenever it is already in the library.
    """
    if bean is None:
        bean = match_bean(db, owner, coffee_data) or transient_bean(owner, coffee_data)

    roast_dose = starting_dose_for_roast(bean.roast_level_ord, _basket_g(setup))
    result = recommend(
        db,
        owner,
        setup,
        bean,
        dose_g,
        default_dose_g=roast_dose or get_default_dose_g(db, owner),
        explain=explain and allow(owner, "explain"),
    )
    coffee_data["preferred_dose_g"] = result.recipe.dose_g
    coffee_data["dose_from_roast"] = (
        dose_g is None
        and roast_dose is not None
        and result.recipe.basis in ("prior", "setup_law")
    )

    # Mapped[int] describes a stored row; a transient bean has no id yet.
    if bean.id is not None:  # pyright: ignore[reportUnnecessaryComparison]
        coffee_data["bean_id"] = bean.id
    # A scanned bag's recipe is stored too, without a coffee until its first
    # shot creates one (shots.save_shot fills it in).
    recommendation_id = persist_recommendation(db, owner, result, setup, bean)

    return {
        "coffee_data": coffee_data,
        "recommendation_id": recommendation_id,
        **serialize_result(result),
    }


# exclude_unset: coffee_data comes back with exactly the keys it had. Without it
# CoffeeDataOut's defaults would add null bean fields to every echo; the strict
# models are unaffected, since every one of their fields is always set.
@router.post("/api/analyze", response_model=ScanOut, response_model_exclude_unset=True)
def analyze_image(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
    setup: BrewSetup = Depends(active_setup),
) -> dict[str, Any]:
    content_type = (file.content_type or "").lower()
    if content_type not in _ALLOWED_IMAGE_TYPES:
        raise HTTPException(
            status_code=400, detail="File must be a JPEG, PNG or WebP image."
        )

    # One byte past the limit is enough to know it is too big, without
    # reading an arbitrarily large upload into memory first.
    content = file.file.read(MAX_UPLOAD_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"Image exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.",
        )

    if not allow(owner, "scan"):
        raise HTTPException(
            status_code=429,
            detail="No more bag scans today. Tap the pencil to enter the coffee by hand.",
        )
    db.rollback()  # hold no connection while the model reads, up to 45 s
    try:
        coffee_data = analyze_coffee_bag(content)
    except VisionError as exc:
        # Only in the log: it can quote the provider's answer.
        logger.warning("[%s] bag not read: %s", request_id(), exc)
        raise HTTPException(
            status_code=422,
            detail=f"The bag could not be read this time. Try again, {_BY_HAND}",
        ) from exc
    if is_unnamed(coffee_data.get("name")) and is_unnamed(coffee_data.get("roaster")):
        raise HTTPException(
            status_code=422,
            detail="No coffee name was found on that photo. Try again with the "
            f"front of the bag, {_BY_HAND}",
        )

    folder = uploads_dir()
    if folder is not None:
        image_name = f"{uuid.uuid4().hex}.jpg"
        path = folder / image_name
        try:
            # Not the file as it came: that says where it was taken.
            path.write_bytes(clean_jpeg(content, _KEPT_PHOTO_SIDE))
            record_upload(db, owner, image_name)
            coffee_data["image_name"] = image_name
        except Exception:
            # The recipe matters more than the photo. A file nobody is recorded
            # as owning could never be found again to delete, so it goes too.
            db.rollback()
            path.unlink(missing_ok=True)
            logger.warning("Could not keep the photo in %s", folder, exc_info=True)

    bean = match_bean(db, owner, coffee_data)
    library_match: dict[str, Any] | None = None
    if bean is not None:
        printed = parse_roast_date(coffee_data.get("roast_date"))
        is_new = printed is not None and printed != bean.roast_date
        library_match = {
            "new_roast_date": printed.isoformat() if printed and is_new else None
        }
        # The recipe is computed from the stored coffee, so show that one.
        coffee_data.update(bean_coffee_data(bean))

    return {
        **_recommend(db, owner, setup, coffee_data, bean=bean),
        "library_match": library_match,
    }


@router.post(
    "/api/recommendation",
    response_model=RecommendationOut,
    response_model_exclude_unset=True,
)
def refresh_recommendation(
    body: RecommendationRequest,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
    setup: BrewSetup = Depends(active_setup),
) -> dict[str, Any]:
    """Regenerate the recipe for a scanned bag or a coffee already saved.

    Called when the dose changes, when the active setup changes, and when the
    user opens one of their existing coffees to fine-tune it. Passing
    `bean_id` uses the stored row, so the engine sees the real roast date and
    roast level rather than re-parsing strings, and the resulting
    recommendation is recorded against that bean.
    """
    bean: Bean | None = None
    if body.bean_id is not None:
        bean = (
            db.query(Bean).filter(Bean.id == body.bean_id, Bean.owner == owner).first()
        )
        if bean is None:
            raise HTTPException(status_code=404, detail="Coffee not found")
        coffee_data = bean_coffee_data(bean)
    else:
        coffee_data = dict(body.coffee_data or {})

    try:
        return _recommend(
            db,
            owner,
            setup,
            coffee_data,
            bean=bean,
            dose_g=body.dose_g,
            explain=body.explain,
        )
    except Exception as exc:
        raise server_error(exc, "refresh recommendation") from exc


@router.get("/api/fit", response_model=FitOut)
def get_fit(
    bean_id: int | None = None,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
    setup: BrewSetup = Depends(active_setup),
) -> dict[str, Any]:
    """The working behind the current recommendation.

    Read-only and model-free: it runs the same engine pass the recipe came
    from with the prose switched off, so what it returns is the fit that
    produced the number rather than a reconstruction that could disagree
    with it. Nothing is persisted -- opening the view must not write a
    recommendation row.
    """
    bean: Bean | None = None
    if bean_id is not None:
        bean = db.query(Bean).filter(Bean.id == bean_id, Bean.owner == owner).first()
        if bean is None:
            raise HTTPException(status_code=404, detail="Coffee not found")

    # The same default dose _recommend passes, so the fit is the pass the
    # recipe on screen came from.
    roast_dose = (
        starting_dose_for_roast(bean.roast_level_ord, _basket_g(setup))
        if bean
        else None
    )
    try:
        result = recommend(
            db,
            owner,
            setup,
            bean,
            None,
            default_dose_g=roast_dose or get_default_dose_g(db, owner),
            explain=False,
        )
    except Exception as exc:
        raise server_error(exc, "build fit view") from exc

    bean_ids = {s.bean_id for s in result.history if s.bean_id is not None}
    bean_ids.update(result.calibration.bean_offsets)
    names: dict[int, str] = {}
    if bean_ids:
        names = {
            row.id: row.name
            for row in db.query(Bean).filter(Bean.id.in_(bean_ids), Bean.owner == owner)
        }
    return serialize_fit(result, names, bean_id)


@router.post("/api/ai-suggestion", response_model=AiSuggestionOut)
def ai_suggestion(
    body: AiSuggestionRequest,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
    setup: BrewSetup = Depends(active_setup),
) -> dict[str, Any]:
    """EXPERIMENTAL: the next shot as the language model would pull it.

    Independent of the engine by design -- the model never sees the engine's
    recipe -- and stored with ``source='ai'`` so the two can be compared.
    """
    if not suggestion_enabled():
        raise HTTPException(status_code=404, detail="Not found")

    bean: Bean | None
    if body.bean_id is not None:
        bean = (
            db.query(Bean).filter(Bean.id == body.bean_id, Bean.owner == owner).first()
        )
        if bean is None:
            raise HTTPException(status_code=404, detail="Coffee not found")
    else:
        coffee_data = dict(body.coffee_data or {})
        bean = match_bean(db, owner, coffee_data) or transient_bean(owner, coffee_data)

    try:
        facts = suggestion_facts(db, owner, setup, bean)
        suggestion, model = suggest_shot(
            facts, grinder_caps(setup.grinder), machine_caps(setup.machine)
        )
        recommendation_id = persist_suggestion(
            db, owner, setup, bean, suggestion, model
        )
    except SuggestionError as exc:
        logger.warning("AI suggestion failed: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="The AI didn't give a usable answer. Try again in a moment.",
        ) from exc
    except Exception as exc:
        db.rollback()
        raise server_error(exc, "get an AI suggestion") from exc

    return {
        "recommendation_id": recommendation_id,
        **suggestion.model_dump(),
        "similar_coffees": len(facts["similar_coffees"]),
    }


@router.post("/api/feedback", response_model=BeanSavedOut)
def save_feedback(
    body: FeedbackRequest,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
    setup: BrewSetup = Depends(active_setup),
) -> dict[str, Any]:
    """Log a shot. Returns the coffee's id, which is new on a bag's first shot."""
    facts: dict[str, Any] | None = None
    if suggestion_enabled() and body.ai_recommendation_id is None:
        # Read before the shot is stored; see record_unseen_suggestion.
        try:
            subject = known_bean(db, owner, body.coffee_data) or transient_bean(
                owner, body.coffee_data
            )
            facts = suggestion_facts(db, owner, setup, subject)
        except Exception:
            db.rollback()
            logger.warning("no facts for the AI comparison", exc_info=True)

    try:
        log, is_new = save_shot(db, owner, setup, body)
    except Exception as exc:
        db.rollback()
        raise server_error(exc, "save feedback") from exc
    # For a shot sent again, the facts already hold how it came out.
    if is_new and facts is not None and log.ai_recommendation_id is None:
        background.add_task(record_unseen_suggestion, owner, setup.id, log.id, facts)
    return {"status": "saved", "bean_id": log.bean_id}


@router.get("/api/log-images/{image_name}")
def get_log_image(
    image_name: str,
    db: Session = Depends(get_db),
    owner: str = Depends(get_owner),
) -> FileResponse:
    folder = uploads_dir()
    if folder is None:
        raise HTTPException(status_code=404, detail="Image storage is unavailable")
    if not image_name or os.path.basename(image_name) != image_name:
        raise HTTPException(status_code=400, detail="Invalid image name")
    path = folder / image_name
    # Someone else's photo answers exactly like one that does not exist.
    if not owns_upload(db, owner, image_name) or not path.is_file():
        raise HTTPException(status_code=404, detail="Image not found")
    # Checked again on each use, so a shared cache or a signed-out browser never
    # shows it to somebody else.
    return FileResponse(path, headers={"Cache-Control": "private, no-cache"})
