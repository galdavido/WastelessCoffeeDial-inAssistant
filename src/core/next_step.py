"""What to do after the last shot of a coffee: remember, experiment, correct.

``brewing.correct()`` works from the last shot alone, so on its own it cannot
know that an earlier setting of the same coffee was better, and it stops at the
first cup that tasted right. This module puts the coffee's own memory in front
of it (docs/science.md#best-shot):

* the last shot was worse than this coffee's best setting -> go back to it;
* the best is good but not a 5/5 -> one small, labelled grind experiment;
* it is a 5/5 and the last shot confirmed it -> keep that shot's recipe;
* none of these -> the ordinary correction.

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
    GrinderCaps,
    MachineCaps,
    Recipe,
    ShotRecord,
    Target,
    apply_guardrails,
    brew_ratio,
    correct,
    finer_by,
    fresh_note,
    normalised_time,
    shot_noise,
    snap_to_step,
    tasted_right,
    temp_band_for_roast,
    value_of,
)
from .calibration import Calibration

TOP_RATING = 5

# A setting as far as taste memory is concerned: the click and the half gram.
SettingKey = tuple[float, float]


@dataclass(frozen=True)
class BestSetting:
    """The setting of this coffee that has tasted best, and its best shot."""

    key: SettingKey
    score: float
    shot: ShotRecord
    shots: tuple[ShotRecord, ...]

    @property
    def reached_the_top(self) -> bool:
        return self.shot.rating == TOP_RATING


def _key(shot: ShotRecord, caps: GrinderCaps) -> SettingKey | None:
    if shot.grind_clicks is None:
        return None
    return snap_to_step(shot.grind_clicks, caps), round(shot.dose_g * 2) / 2


def _score(shot: ShotRecord) -> float | None:
    """1-5 for a shot that tasted right, None for one that did not.

    A rating beside a complaint ("bitter, 4/5") does not make the setting a
    good one. Tasted right but unrated counts as ``unrated_right_score``.
    """
    if not tasted_right(shot):
        return None
    return (
        float(shot.rating)
        if shot.rating is not None
        else value_of("unrated_right_score")
    )


def best_setting(
    bean_history: Sequence[ShotRecord], caps: GrinderCaps
) -> BestSetting | None:
    """The best-tasting setting in one coffee's history (newest first).

    Judged per setting, not per shot: one lucky puck must not outweigh the
    repeats that went wrong at the same setting. A setting counts only while
    more than half its shots tasted right; the highest mean rating of those
    wins, and the newer setting wins a tie, the coffee being closest to that.
    """
    groups: dict[SettingKey, list[ShotRecord]] = {}
    for shot in bean_history:
        key = _key(shot, caps)
        if key is not None and normalised_time(shot) is not None:
            groups.setdefault(key, []).append(shot)

    best: BestSetting | None = None
    for key, shots in groups.items():  # insertion order: newest setting first
        right = [(s, score) for s in shots if (score := _score(s)) is not None]
        if len(right) * 2 <= len(shots):
            continue
        score = statistics.fmean(value for _, value in right)
        if best is None or score > best.score:
            # max() keeps the first of equals, which is the newest.
            top = max(right, key=lambda pair: pair[1])[0]
            best = BestSetting(key, score, top, tuple(shots))
    return best


def _held_temperature(
    shot: ShotRecord, machine: MachineCaps, roast_level_ord: int | None
) -> float | None:
    """The temperature that shot was pulled at, or the roast's if unrecorded."""
    if not machine.temp_controllable:
        return None
    if shot.brew_temp_c is not None:
        return shot.brew_temp_c
    return round(sum(temp_band_for_roast(roast_level_ord)) / 2.0, 1)


def _recipe_of(
    best: BestSetting,
    last: ShotRecord,
    caps: GrinderCaps,
    machine: MachineCaps,
    calibration: Calibration,
    roast_level_ord: int | None,
    dose_g: float | None,
    notes: tuple[str, ...],
    returning: bool,
) -> Recipe | None:
    """The best shot's own recipe: to go back to, or to keep."""
    shot = best.shot
    assert shot.grind_clicks is not None and last.grind_clicks is not None
    ratio = brew_ratio(shot)
    if ratio is None or shot.time_s is None:
        return None
    dose = shot.dose_g if dose_g is None else dose_g
    clicks = shot.grind_clicks
    moved = abs(dose - shot.dose_g) >= value_of("dose_pair_min_diff_g")
    if moved and calibration.beta:
        # Another dose: move the grind by what the dose does to the time.
        clicks -= calibration.gamma * math.log(dose / shot.dose_g) / calibration.beta
    clicks = snap_to_step(clicks, caps)

    rated = f" ({shot.rating}/5)" if shot.rating is not None else ""
    if returning:
        note = (
            f"go back to {clicks:g}: your best shot of this coffee{rated} was at "
            f"{shot.grind_clicks:g}, and the last one at {last.grind_clicks:g} was "
            f"not as good"
        )
    else:
        note = (
            f"this is the setting of your best shot of this coffee{rated} and the "
            f"last one tasted right too -- keep that recipe and repeat it"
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
        notes=(*notes, note),
        grind_note=note,
        anchor_clicks=last.grind_clicks,
        step="return_to_best" if returning else None,
    )


def _experiment_from(
    best: BestSetting,
    last: ShotRecord,
    bean_history: Sequence[ShotRecord],
    target: Target,
    caps: GrinderCaps,
    machine: MachineCaps,
    calibration: Calibration,
    roast_level_ord: int | None,
    dose_g: float | None,
) -> Recipe | None:
    """One step from a good setting, or None when there is nothing to learn.

    Toward the middle of the time band first, then the other side; a setting
    this coffee has already been pulled at is never proposed again, which is
    what ends the search.
    """
    ratio = brew_ratio(last)
    if ratio is None or not target.ratio_lo <= ratio <= target.ratio_hi:
        return None
    dose = last.dose_g if dose_g is None else dose_g
    if abs(dose - last.dose_g) >= value_of("dose_pair_min_diff_g"):
        return None  # The dose is already the change; one lever at a time.

    times = [tr for s in best.shots if (tr := normalised_time(s)) is not None]
    middle = (target.tr_lo + target.tr_hi) / 2.0
    toward = 1.0 if statistics.median(times) < middle else -1.0
    tried = {_key(s, caps) for s in bean_history}
    start, half_gram = best.key
    for direction in (toward, -toward):
        clicks = finer_by(start, direction * value_of("experiment_steps"), caps)
        if (clicks, half_gram) in tried:
            continue
        if caps.min_clicks is not None and clicks < caps.min_clicks:
            continue
        if caps.max_clicks is not None and clicks > caps.max_clicks:
            continue
        way = "finer" if direction > 0 else "coarser"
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
            yield_g=last.yield_g,
            brew_temp_c=_held_temperature(last, machine, roast_level_ord),
            target_time_lo_s=lo,
            target_time_s=hi,
            notes=(note,),
            grind_note=note,
            anchor_clicks=last.grind_clicks,
            step="experiment",
        )
    return None


def remembered_step(
    bean_history: Sequence[ShotRecord],
    target: Target,
    caps: GrinderCaps,
    machine: MachineCaps,
    calibration: Calibration,
    days_since_roast: int | None = None,
    roast_level_ord: int | None = None,
    dose_g: float | None = None,
) -> Recipe | None:
    """The step this coffee's own taste history calls for, or None.

    None hands the shot to ``brewing.correct()``: no setting has tasted right
    yet, the last shot failed at the best setting itself, or the coffee is
    settled and there is nothing to change.
    """
    last = bean_history[0]
    best = best_setting(bean_history, caps)
    if best is None or last.grind_clicks is None:
        return None

    warning = fresh_note(days_since_roast)
    last_score = _score(last)
    returning = _key(last, caps) != best.key
    if returning and last_score is not None and last_score >= best.score:
        return None
    if returning or (last_score is not None and best.reached_the_top):
        return _recipe_of(
            best,
            last,
            caps,
            machine,
            calibration,
            roast_level_ord,
            dose_g,
            (warning,) if warning else (),
            returning,
        )

    if (
        last_score is None
        or last.rating is None  # nothing to compare the next cup with
        or warning is not None  # still degassing: the target itself is moving
    ):
        return None
    return _experiment_from(
        best,
        last,
        bean_history,
        target,
        caps,
        machine,
        calibration,
        roast_level_ord,
        dose_g,
    )


def corrected_recipe(
    bean_history: Sequence[ShotRecord],
    target: Target,
    caps: GrinderCaps,
    machine: MachineCaps,
    calibration: Calibration,
    days_since_roast: int | None = None,
    roast_level_ord: int | None = None,
    dose_g: float | None = None,
) -> Recipe:
    """The next recipe for a coffee that has shots (newest first), guarded."""
    recipe = remembered_step(
        bean_history,
        target,
        caps,
        machine,
        calibration,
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
        )
    recipe = apply_guardrails(
        recipe,
        caps,
        machine,
        bean_history,
        target,
        calibration.beta,
        calibration.gamma,
    )
    if recipe.step is not None and recipe.grind_clicks == recipe.anchor_clicks:
        # A guardrail held the grind where it was, so no step is being taken.
        recipe = replace(recipe, step=None)
    return recipe
