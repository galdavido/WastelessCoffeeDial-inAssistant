"""What to do after the last shot of a coffee: remember, experiment, correct.

``brewing.correct()`` works from one recipe, so on its own it cannot know that
an earlier one of the same coffee was better, and it stops at the first that
tasted right. This module puts the coffee's own memory in front of it
(docs/science.md#best-shot):

* the last shot's recipe is worse than this coffee's best -> go back to it;
* the best is confirmed but not a 5/5 -> one small, labelled grind experiment;
* it is a confirmed 5/5 -> keep that shot's recipe;
* none of these -> the ordinary correction, or the same shot once more.

"Worse", "best" and "confirmed" are judged from every tasting of a recipe, not
from one cup (``core.taste``).

Pure like ``brewing``: no database, no network. ``corrected_recipe()`` is the
one path the engine and the eval harness both take, so what is measured is what
is recommended.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, replace

from .brewing import (
    ESPRESSO,
    GrinderCaps,
    MachineCaps,
    Recipe,
    ShotRecord,
    Step,
    Target,
    TasteReading,
    apply_guardrails,
    correct,
    finer_by,
    fresh_note,
    normalised_time,
    ratio_in_band,
    recipe_ratio,
    shot_noise,
    snap_to_step,
    tasted_right,
    temp_band_for_roast,
    value_of,
)
from .calibration import Calibration
from .taste import (
    Estimate,
    beats,
    clear_complaint,
    estimate_quality,
    group_recipes,
    quality,
    rating_noise,
    read_taste,
    same_recipe,
    taste_noise,
)


@dataclass(frozen=True)
class RecipeRecord:
    """One recipe of this coffee: its best shot, its shots, how good it is."""

    shot: ShotRecord
    shots: tuple[ShotRecord, ...]
    estimate: Estimate
    # Its recent tastings say sour or bitter, whatever it scored before: the
    # coffee, or the bag, has moved on.
    off: bool

    @property
    def right(self) -> tuple[ShotRecord, ...]:
        return tuple(s for s in self.shots if tasted_right(s))

    @property
    def tasted(self) -> int:
        return sum(1 for s in self.shots if quality(s) is not None)

    @property
    def reached_the_top(self) -> bool:
        mean = statistics.fmean(quality(s) or 0.0 for s in self.right)
        return mean >= value_of("top_rating")


def _same_setting(caps: GrinderCaps) -> float:
    """Settings closer than this are one recipe: less than half a useful move."""
    return caps.move_clicks / 2.0


def _records(
    bean_history: Sequence[ShotRecord],
    rating_sd: float,
    taste_sd: float,
    near: float,
) -> tuple[RecipeRecord, ...]:
    """Every judged recipe of this coffee, the most recently pulled first."""
    timed = [
        s
        for s in bean_history
        if s.grind_clicks is not None and normalised_time(s) is not None
    ]
    out: list[RecipeRecord] = []
    for shots in group_recipes(timed, near):
        estimate = estimate_quality(shots, rating_sd)
        if estimate is not None:
            # max() keeps the first of equals, which is the newest.
            top = max(shots, key=lambda s: (tasted_right(s), quality(s) or 0.0))
            off = read_taste(shots[0], shots, taste_sd, near).verdict == "off"
            out.append(RecipeRecord(top, shots, estimate, off))
    return tuple(out)


def _candidates(records: Sequence[RecipeRecord]) -> list[RecipeRecord]:
    """The recipes worth returning to.

    Right more often than not, not off lately, and at a ratio the engine would
    recommend: any other would be clamped into a different recipe.
    """
    return [
        r
        for r in records
        if len(r.right) * 2 > r.tasted
        and not r.off
        and ratio_in_band(recipe_ratio(r.shot) or 0.0, ESPRESSO)
    ]


def _best(records: Sequence[RecipeRecord]) -> RecipeRecord | None:
    # Oldest first: on a full tie the recipe that was there before stays, or
    # every equal experiment would become the new place to search from.
    oldest_first = _candidates(records)[::-1]
    ranked = sorted(
        oldest_first,
        key=lambda r: (r.tasted, r.estimate.mean),
        reverse=True,
    )
    if not ranked:
        return None
    best = ranked[0]
    for record in ranked[1:]:
        if beats(record.estimate, best.estimate):
            best = record
    return best


def best_recipe(
    bean_history: Sequence[ShotRecord],
    rating_sd: float,
    taste_sd: float,
    near: float = 0.0,
) -> RecipeRecord | None:
    """The best recipe in one coffee's history (newest first).

    The most tasted one, unless another beats it by more than the tasting
    noise: a single 5/5 does not displace a recipe that was good every time.
    """
    return _best(_records(bean_history, rating_sd, taste_sd, near))


def _used_up(record: RecipeRecord, best: RecipeRecord) -> bool:
    """Whether a recipe has had its fair trial against the best."""
    ahead = record.estimate.mean > best.estimate.mean
    return record.tasted >= value_of("fair_trial_tastings") + (1 if ahead else 0)


def _ruled_out(record: RecipeRecord, best: RecipeRecord) -> bool:
    return _used_up(record, best) or any(clear_complaint(s) for s in record.shots)


def _held_temperature(
    shot: ShotRecord, machine: MachineCaps, roast_level_ord: int | None
) -> float | None:
    """The temperature that shot was pulled at, or the roast's if unrecorded."""
    if not machine.temp_controllable:
        return None
    if shot.brew_temp_c is not None:
        return shot.brew_temp_c
    return round(sum(temp_band_for_roast(roast_level_ord)) / 2.0, 1)


def _what_differs(shot: ShotRecord, last: ShotRecord) -> str:
    """How two recipes at the same click differ, for a note."""
    here, there = recipe_ratio(shot), recipe_ratio(last)
    if (
        here is not None
        and there is not None
        and abs(here - there) > value_of("recipe_ratio_tolerance")
    ):
        return f" with a {'shorter' if here < there else 'longer'} yield"
    if shot.brew_temp_c is not None and shot.brew_temp_c != last.brew_temp_c:
        return f" at {shot.brew_temp_c:g} C"
    return ""


def _recipe_of(
    record: RecipeRecord,
    last: ShotRecord,
    caps: GrinderCaps,
    machine: MachineCaps,
    calibration: Calibration,
    roast_level_ord: int | None,
    dose_g: float | None,
    step: Step | None,
    reason: str = "",
) -> Recipe | None:
    """A recipe pulled before: to go back to, to try again, or to keep.

    ``reason`` says what the last shot did to be left behind, for the note.
    """
    shot = record.shot
    ratio = recipe_ratio(shot)
    if ratio is None or shot.time_s is None or shot.grind_clicks is None:
        return None
    dose = shot.dose_g if dose_g is None else dose_g
    clicks = shot.grind_clicks
    moved = abs(dose - shot.dose_g) >= value_of("dose_pair_min_diff_g")
    if moved and calibration.beta:
        # Another dose: move the grind by what the dose does to the time.
        clicks -= calibration.gamma * math.log(dose / shot.dose_g) / calibration.beta
    clicks = snap_to_step(clicks, caps)

    rated = f" ({shot.rating}/5)" if shot.rating is not None else ""
    if step == "return_to_best":
        where = f"{shot.grind_clicks:g}"
        if shot.grind_clicks == last.grind_clicks:
            where += _what_differs(shot, last)
        note = (
            f"go back to {clicks:g}: your best recipe for this coffee{rated} was at "
            f"{where}, and the last one at {last.grind_clicks:g} {reason}"
        )
    elif step == "experiment":
        note = (
            f"a small experiment: {shot.grind_clicks:g} once scored higher{rated} than "
            f"the recipe you keep, so give it another cup -- if it does not hold up, "
            f"the next recipe goes back"
        )
    else:
        agreed = (
            "more than one cup agrees" if len(record.right) > 1 else "it tasted right"
        )
        note = (
            f"this is your best recipe for this coffee{rated} and {agreed} -- keep "
            f"it and repeat it"
        )
    if moved:
        note += f"; the setting is adjusted for {dose:g} g instead of {shot.dose_g:g} g"
    own_time = float(round(shot.time_s))
    return Recipe(
        dose_g=dose,
        grind_clicks=clicks,
        yield_g=round(ratio * dose, 1),
        brew_temp_c=_held_temperature(shot, machine, roast_level_ord),
        target_time_lo_s=own_time,
        target_time_s=own_time,
        notes=(note,),
        grind_note=note,
        anchor_clicks=last.grind_clicks,
        step=step,
    )


def _next_neighbour(
    best: RecipeRecord,
    records: Sequence[RecipeRecord],
    target: Target,
    caps: GrinderCaps,
) -> float | None:
    """The setting one step from the best that is still worth a cup.

    One nobody has judged yet before one that is still open, and toward the
    middle of the time band before away from it.
    """
    assert best.shot.grind_clicks is not None
    start = snap_to_step(best.shot.grind_clicks, caps)
    times = [tr for s in best.shots if (tr := normalised_time(s)) is not None]
    middle = (target.tr_lo + target.tr_hi) / 2.0
    toward = 1.0 if statistics.median(times) < middle else -1.0
    still_open: float | None = None
    for direction in (toward, -toward):
        clicks = finer_by(start, direction * value_of("experiment_steps"), caps)
        if caps.min_clicks is not None and clicks < caps.min_clicks:
            continue
        if caps.max_clicks is not None and clicks > caps.max_clicks:
            continue
        there = replace(best.shot, grind_clicks=clicks)
        known = [
            r
            for r in records
            if any(same_recipe(s, there, _same_setting(caps)) for s in r.shots)
        ]
        if not known:
            return clicks
        if still_open is None and not any(_ruled_out(r, best) for r in known):
            still_open = clicks
    return still_open


def _experiment_from(
    best: RecipeRecord,
    records: Sequence[RecipeRecord],
    last: ShotRecord,
    target: Target,
    caps: GrinderCaps,
    machine: MachineCaps,
    calibration: Calibration,
    roast_level_ord: int | None,
    dose_g: float | None,
) -> Recipe | None:
    """A cup that could beat a confirmed recipe, or None when none is left."""
    ratio = recipe_ratio(last)
    if ratio is None or not ratio_in_band(ratio, target):
        return None
    dose = last.dose_g if dose_g is None else dose_g
    same_dose = value_of("dose_pair_min_diff_g")
    if abs(dose - last.dose_g) >= same_dose:
        return None  # The dose is already the change; one lever at a time.

    unproven = [
        r
        for r in _candidates(records)
        if r.estimate.mean > best.estimate.mean
        and not _ruled_out(r, best)
        and (dose_g is None or abs(dose_g - r.shot.dose_g) < same_dose)
    ]
    if unproven:
        record = max(unproven, key=lambda r: r.estimate.mean)
        return _recipe_of(
            record,
            last,
            caps,
            machine,
            calibration,
            roast_level_ord,
            dose_g,
            "experiment",
        )

    clicks = _next_neighbour(best, records, target, caps)
    if clicks is None or last.grind_clicks is None:
        return None
    start = last.grind_clicks
    way = "finer" if (clicks - start) * caps.finer_sign > 0 else "coarser"
    note = (
        f"a small experiment: {start:g} is good but not yet a top score, so "
        f"try {clicks:g}, one step {way}, and change nothing else -- if it is "
        f"worse, the next recipe goes back"
    )
    time_s = last.time_s or 0.0
    expected = time_s * math.exp((calibration.beta or 0.0) * (clicks - start))
    lo, hi = sorted((float(round(time_s)), float(round(expected))))
    return Recipe(
        dose_g=dose,
        grind_clicks=clicks,
        yield_g=round(ratio * dose, 1),
        brew_temp_c=_held_temperature(last, machine, roast_level_ord),
        target_time_lo_s=lo,
        target_time_s=hi,
        notes=(note,),
        grind_note=note,
        anchor_clicks=last.grind_clicks,
        step="experiment",
    )


def _reason_to_return(
    last: ShotRecord,
    best: RecipeRecord,
    records: Sequence[RecipeRecord],
    reading: TasteReading,
    target: Target,
    near: float,
) -> str | None:
    """Why the recipe the last shot tried has lost to the best one, or None."""
    if reading.verdict == "off":
        return f"tasted {'sour' if reading.side < 0 else 'bitter'}"
    here = next((r for r in records if any(s is last for s in r.shots)), None)
    if here is None:
        here = next((r for r in records if same_recipe(r.shot, last, near)), None)
    if here is not None:
        if beats(best.estimate, here.estimate):
            return "was not as good"
        if _used_up(here, best):
            return f"is not clearly better after {here.tasted} cups"
    # Neither time nor taste speaks for it, so it earns no second cup.
    tr = normalised_time(last)
    in_band = tr is not None and target.tr_lo <= tr <= target.tr_hi
    if not in_band and reading.verdict not in ("promising", "confirmed"):
        return "missed the time without a taste to speak for it"
    return None


def remembered_step(
    bean_history: Sequence[ShotRecord],
    target: Target,
    caps: GrinderCaps,
    machine: MachineCaps,
    calibration: Calibration,
    reading: TasteReading,
    rating_sd: float,
    taste_sd: float,
    days_since_roast: int | None = None,
    roast_level_ord: int | None = None,
    dose_g: float | None = None,
) -> Recipe | None:
    """The step this coffee's own taste history calls for, or None.

    ``reading`` is the verdict on the last shot's recipe; ``rating_sd`` and
    ``taste_sd`` are the taster's scatter. None hands the shot to ``brewing.correct()``: no
    recipe has tasted right yet, the last one needs another cup or a
    correction, or the coffee is settled and there is nothing to change.
    """
    last = bean_history[0]
    near = _same_setting(caps)
    records = _records(bean_history, rating_sd, taste_sd, near)
    best = _best(records)
    if best is None or last.grind_clicks is None:
        return None

    step: Step | None = None
    reason: str | None = None
    if not any(s is last for s in best.shots):
        reason = _reason_to_return(last, best, records, reading, target, near)
        if reason is None:
            return None
        step = "return_to_best"
    elif reading.verdict != "confirmed":
        return None

    warning = fresh_note(days_since_roast)
    if step == "return_to_best" or best.reached_the_top:
        recipe = _recipe_of(
            best,
            last,
            caps,
            machine,
            calibration,
            roast_level_ord,
            dose_g,
            step,
            reason or "",
        )
        if recipe is not None and warning:
            recipe = replace(recipe, notes=(warning, *recipe.notes))
        return recipe
    if (
        last.rating is None  # nothing to compare the next cup with
        or warning is not None  # still degassing: the target itself is moving
    ):
        return None
    return _experiment_from(
        best,
        records,
        last,
        target,
        caps,
        machine,
        calibration,
        roast_level_ord,
        dose_g,
    )


def proven_time(
    recipe: Recipe,
    bean_history: Sequence[ShotRecord],
    caps: GrinderCaps,
    setup_history: Sequence[ShotRecord] = (),
) -> float | None:
    """The shot time that already tasted right on this coffee, or None.

    For display beside the usual band, never a target of its own. A recipe
    aimed at one earlier shot's time names that shot's; any other gets the
    time of the coffee's best recipe.
    """
    if not bean_history:
        return None
    lo, hi = recipe.target_time_lo_s, recipe.target_time_s
    if hi is not None and lo == hi:
        return hi
    tastings = setup_history or bean_history
    near = _same_setting(caps)
    best = best_recipe(
        bean_history, rating_noise(tastings, near), taste_noise(tastings, near), near
    )
    if best is None or best.shot.time_s is None:
        return None
    return float(round(best.shot.time_s))


def corrected_recipe(
    bean_history: Sequence[ShotRecord],
    target: Target,
    caps: GrinderCaps,
    machine: MachineCaps,
    calibration: Calibration,
    days_since_roast: int | None = None,
    roast_level_ord: int | None = None,
    dose_g: float | None = None,
    setup_history: Sequence[ShotRecord] = (),
) -> Recipe:
    """The next recipe for a coffee that has shots (newest first), guarded.

    ``setup_history`` is every shot on the setup: how consistent the taster is
    shows in the repeats of any coffee. Left out, this coffee's shots stand in.
    """
    tastings = setup_history or bean_history
    near = _same_setting(caps)
    taste_sd = taste_noise(tastings, near)
    reading = read_taste(bean_history[0], bean_history, taste_sd, near)
    recipe = remembered_step(
        bean_history,
        target,
        caps,
        machine,
        calibration,
        reading,
        rating_noise(tastings, near),
        taste_sd,
        days_since_roast,
        roast_level_ord,
        dose_g,
    )
    if recipe is None:
        recipe = correct(
            bean_history[0],
            target,
            calibration.beta,
            caps,
            machine,
            days_since_roast=days_since_roast,
            roast_level_ord=roast_level_ord,
            dose_g=dose_g,
            gamma=calibration.gamma,
            noise_ln=shot_noise(bean_history)[0],
            replicates=bean_history,
            taste=reading,
        )
    asked = recipe.grind_clicks
    recipe = apply_guardrails(
        recipe,
        caps,
        machine,
        bean_history,
        target,
        calibration.beta,
        calibration.gamma,
    )
    if (
        recipe.step is not None
        and recipe.grind_clicks != asked
        and recipe.grind_clicks == recipe.anchor_clicks
    ):
        # A guardrail held the grind where it was, so no step is being taken.
        recipe = replace(recipe, step=None)
    return recipe
