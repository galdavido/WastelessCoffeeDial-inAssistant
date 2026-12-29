"""Turning a logged shot into a stored row: normalising values, quality, saving."""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy import func, select

from database.models import Bean, BrewSetup, DialInLog, Recommendation, as_float

from .beans import latest_photo_log, match_bean, transient_bean
from .parsing import parse_grind_clicks
from .setups import get_default_dose_g
from .uploads import owns_upload
from .web_schemas import FeedbackRequest, LogDetailsInput, ShotOutcomeInput


def classify_data_quality(
    *,
    grind_clicks: float | None,
    time_s: int | None,
    yield_g: float | None,
    rating: int | None,
    taste_axis: str | None,
    astringent: bool | None = None,
) -> str:
    """'measured' only when the engine has what it needs to learn from a shot.

    Calibration reads 'measured' rows exclusively, so this is the gate that
    keeps guessed or half-filled shots out of the physics.
    """
    # Drying is a report too: only True counts, False is just an unanswered box.
    has_outcome = rating is not None or taste_axis is not None or astringent is True
    complete = (
        grind_clicks is not None
        and time_s is not None
        and yield_g is not None
        and has_outcome
    )
    return "measured" if complete else "partial"


def outcome_columns(
    *,
    grind_clicks: float | None,
    yield_g: float | None,
    time_s: float | None,
    taste_axis: str | None,
    astringent: bool | None,
    rating: int | None,
    choked: bool,
) -> dict[str, Any]:
    """The columns that say how a shot came out, and what it is good for.

    A choked shot has no outcome: whatever a form still held is dropped, so
    that nothing nobody measured is ever read as a measurement.
    """
    if choked:
        yield_g = time_s = taste_axis = astringent = rating = None
    # The wizard's timer measures tenths; the column is whole seconds.
    seconds = None if time_s is None else round(time_s)
    return {
        "yield_g": yield_g,
        "time_s": seconds,
        "taste_axis": taste_axis,
        "astringent": astringent,
        "rating": rating,
        "choked": choked,
        "data_quality": classify_data_quality(
            grind_clicks=grind_clicks,
            time_s=seconds,
            yield_g=yield_g,
            rating=rating,
            taste_axis=taste_axis,
            astringent=astringent,
        ),
    }


def resolve_log_values(
    log: LogDetailsInput | None, db: Any, owner: str
) -> dict[str, Any]:
    """Normalise a log payload without inventing measurements.

    Anything the user did not supply stays None. Before this, absent values
    were filled with yield_g = dose*2, time_s = 28 and rating = 5, and those
    fabricated rows were later retrieved as real successful shots -- the
    system learned from its own defaults. The dose default is retained
    because it is a stored user preference, not a guess about an outcome.
    """
    dose = get_default_dose_g(db, owner)
    if log and log.dose_g is not None and log.dose_g > 0:
        dose = float(log.dose_g)

    yield_g = (
        float(log.yield_g)
        if log and log.yield_g is not None and log.yield_g > 0
        else None
    )
    time_s = (
        round(log.time_s) if log and log.time_s is not None and log.time_s > 0 else None
    )
    rating = max(1, min(5, int(log.rating))) if log and log.rating is not None else None

    grind_setting = "Unknown"
    if log and log.grind_setting:
        grind_setting = log.grind_setting.strip() or "Unknown"
    grind_clicks = parse_grind_clicks(grind_setting)

    notes = None
    if log and log.tasting_notes:
        notes = log.tasting_notes.strip() or None

    return {
        "dose_g": dose,
        "yield_g": yield_g,
        "time_s": time_s,
        "rating": rating,
        "grind_setting": grind_setting,
        "grind_clicks": grind_clicks,
        "tasting_notes": notes,
        "data_quality": classify_data_quality(
            grind_clicks=grind_clicks,
            time_s=time_s,
            yield_g=yield_g,
            rating=rating,
            taste_axis=None,
        ),
    }


def new_shot(owner: str, bean_id: int, setup: BrewSetup, **fields: Any) -> DialInLog:
    """A shot row logged on `setup`: its equipment is the setup's."""
    return DialInLog(
        owner=owner,
        bean_id=bean_id,
        grinder_id=setup.grinder_id,
        machine_id=setup.machine_id,
        setup_id=setup.id,
        **fields,
    )


def known_bean(db: Any, owner: str, coffee_data: dict[str, Any]) -> Bean | None:
    """The library coffee a shot belongs to, or None for a bag not stored yet.

    An explicit id beats the fuzzy name match: find_existing_bean's 0.9
    similarity threshold is a good guess at identity but is not identity, so a
    shot logged against a known bean must never land on a similarly-named one.
    """
    explicit_id = coffee_data.get("bean_id")
    if isinstance(explicit_id, int) or (
        isinstance(explicit_id, str) and explicit_id.isdigit()
    ):
        bean = db.get(Bean, int(explicit_id))
        # A bean_id from another user's library must not attach a shot.
        if bean is not None and bean.owner == owner:
            return bean
    return match_bean(db, owner, coffee_data)


def _bean_for_shot(db: Any, owner: str, coffee_data: dict[str, Any]) -> Bean:
    """The coffee a shot belongs to, created on its first shot."""
    existing = known_bean(db, owner, coffee_data)
    if existing is not None:
        return existing

    bean = transient_bean(owner, coffee_data)
    db.add(bean)
    db.flush()
    return bean


def _proposals(
    db: Any, owner: str, bean: Bean, ids: tuple[int | None, ...]
) -> dict[str, int]:
    """The recommendations a shot was pulled beside, as {source: id}.

    The client echoes the ids it was shown. Only this user's count: otherwise
    any id would attach a stranger's recommendation to this shot, and the shot
    history would then show their suggested grind. Filed by each row's own
    source, so a cached client that sends an AI id as `recommendation_id` is
    still recorded correctly.
    """
    found: dict[str, int] = {}
    for rec in db.query(Recommendation).filter(
        Recommendation.id.in_([i for i in ids if i is not None]),
        Recommendation.owner == owner,
    ):
        found[rec.source] = rec.id
        # Proposed for a scanned bag before its first shot stored the coffee.
        if rec.bean_id is None:
            rec.bean_id = bean.id
    return found


def _ai_proposal_since_last_shot(
    db: Any, owner: str, setup: BrewSetup, bean: Bean
) -> int | None:
    """The newest AI proposal the user saw for this coffee and has not used up.

    The page forgets the card when it reloads or the dose changes; the user has
    still read it, so the shot must not be filed as pulled without one.
    """
    newest_shot = (
        db.query(func.max(DialInLog.created_at))
        .filter(DialInLog.owner == owner, DialInLog.bean_id == bean.id)
        .scalar()
    )
    query = db.query(Recommendation).filter(
        Recommendation.owner == owner,
        Recommendation.source == "ai",
        Recommendation.bean_id == bean.id,
        Recommendation.setup_id == setup.id,
    )
    if newest_shot is not None:
        query = query.filter(Recommendation.created_at > newest_shot)
    for rec in query.order_by(Recommendation.id.desc()):
        # An unseen one is stored after its shot, so it is newer than it too.
        stored: dict[str, Any] = rec.inputs_json or {}
        if stored.get("shown") is not False:
            return int(rec.id)
    return None


def _saved_already(
    db: Any, owner: str, recommendation_id: int | None, **outcome: Any
) -> DialInLog | None:
    """This very shot, stored by a save whose answer never reached the phone.

    The app uses each recipe for one shot, so the same outcome on the same
    recipe is the same shot sent again. Without a recipe, nothing says so.
    The lock makes a second copy wait until the first one is stored.
    """
    if recommendation_id is None:
        return None
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(owner))))
    query = db.query(DialInLog).filter(
        DialInLog.owner == owner, DialInLog.recommendation_id == recommendation_id
    )
    for column, value in outcome.items():
        query = query.filter(getattr(DialInLog, column).is_not_distinct_from(value))
    found: DialInLog | None = query.first()
    return found


def save_shot(
    db: Any, owner: str, setup: BrewSetup, body: FeedbackRequest
) -> tuple[DialInLog, bool]:
    """Record a shot from the wizard. Returns its row, and whether it is new.

    One transaction: a first shot on a new bag creates the coffee and the shot
    together, or neither.
    """
    # The grind value comes from what the user actually set. It is never
    # recovered by parsing the LLM's prose -- that round-trip is what fed
    # generated numbers back in as if they were measurements.
    grind_setting = body.actual_grind.strip() if body.actual_grind else "Unknown"
    grind_clicks = parse_grind_clicks(grind_setting)
    outcome = outcome_columns(
        grind_clicks=grind_clicks,
        yield_g=body.yield_g,
        time_s=body.time_s,
        taste_axis=body.taste_axis,
        astringent=body.astringent,
        rating=body.rating,
        choked=body.choked,
    )
    dose_g = body.dose_g if body.dose_g is not None else get_default_dose_g(db, owner)

    saved = _saved_already(
        db,
        owner,
        body.recommendation_id,
        grind_setting=grind_setting,
        dose_g=dose_g,
        **outcome,
    )
    if saved is not None:
        return saved, False

    bean = _bean_for_shot(db, owner, body.coffee_data)
    image_name = os.path.basename(
        str(body.image_name or body.coffee_data.get("image_name") or "")
    )

    proposals = _proposals(
        db, owner, bean, (body.recommendation_id, body.ai_recommendation_id)
    )
    ai_recommendation_id = proposals.get("ai") or _ai_proposal_since_last_shot(
        db, owner, setup, bean
    )

    log = new_shot(
        owner,
        bean.id,
        setup,
        grind_setting=grind_setting,
        grind_clicks=grind_clicks,
        dose_g=dose_g,
        # Whatever the user actually measured; anything they left blank
        # stays None rather than being filled with a default.
        **outcome,
        brew_temp_c=body.brew_temp_c,
        preinfusion_s=body.preinfusion_s,
        pause_s=body.pause_s,
        recommendation_id=proposals.get("engine"),
        ai_recommendation_id=ai_recommendation_id,
        image_path=image_name if owns_upload(db, owner, image_name) else None,
    )
    db.add(log)
    db.commit()
    return log, True


def correct_shot(log: DialInLog, body: ShotOutcomeInput) -> None:
    """Replace how a logged shot came out. The caller commits."""
    columns = outcome_columns(
        grind_clicks=as_float(log.grind_clicks), **body.model_dump()
    )
    for column, value in columns.items():
        setattr(log, column, value)


def remove_shot(db: Any, log: DialInLog) -> None:
    """Delete one shot, keeping its coffee and the bag photo. The caller commits.

    The photo hangs on the shot logged after the scan, so it moves to one that
    stays unless another already has one.
    """
    others = [other for other in log.bean.logs if other.id != log.id]
    if log.image_path and others and latest_photo_log(others) is None:
        others[0].image_path = log.image_path
    db.delete(log)
