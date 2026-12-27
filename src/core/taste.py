"""Taste as a noisy measurement: docs/science.md#taste-noise.

One cup is judged by a palate that depends on what came before it, so a tasting
is a reading with noise, not a fact. This module groups shots into recipes,
estimates each recipe's taste and quality from all its tastings, and learns how
consistent the taster is. Pure like ``brewing``: no database, no network.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta

from .brewing import (
    ShotRecord,
    TasteReading,
    brew_ratio,
    prep_comparable,
    recipe_ratio,
    taste_offset,
    tasted_right,
    value_of,
)


@dataclass(frozen=True)
class Estimate:
    """A normal estimate of a recipe's true taste or quality."""

    mean: float
    var: float


# --------------------------------------------------------------------------
# Which shots are repeats of one recipe
# --------------------------------------------------------------------------


def _same_ratio(a: ShotRecord, b: ShotRecord) -> bool:
    """Close as measured, or meant as the same ratio.

    Either is enough: meaning alone would split 37.8 g from 38 g, where one is
    still read as 1:2 and the other is not.
    """
    tolerance = value_of("recipe_ratio_tolerance")
    return any(
        x is not None and y is not None and abs(x - y) <= tolerance
        for x, y in (
            (brew_ratio(a), brew_ratio(b)),
            (recipe_ratio(a), recipe_ratio(b)),
        )
    )


def same_recipe(a: ShotRecord, b: ShotRecord, near: float = 0.0) -> bool:
    """Whether two shots are repeats of one recipe, so their tastes pool.

    Tighter than ``prep_comparable()`` on ratio and temperature: the taste
    levers move those by little, and tastings from before such a step must not
    count against the new recipe. ``near`` is how many clicks apart two settings
    may be on a dial that resolves finer than a cup can. A shot missing its grind or yield is only
    ever a repeat of itself.
    """
    if a is b:
        return True
    if a.grind_clicks is None or b.grind_clicks is None:
        return False
    if (
        a.brew_temp_c is not None
        and b.brew_temp_c is not None
        and abs(a.brew_temp_c - b.brew_temp_c) > value_of("recipe_temp_tolerance_c")
    ):
        return False
    return (
        a.bean_id == b.bean_id
        and (
            a.grind_clicks == b.grind_clicks
            or abs(a.grind_clicks - b.grind_clicks) < near
        )
        and abs(a.dose_g - b.dose_g) < value_of("dose_pair_min_diff_g")
        and _same_ratio(a, b)
        and prep_comparable(a, b)
    )


def group_recipes(
    shots: Sequence[ShotRecord], near: float = 0.0
) -> list[tuple[ShotRecord, ...]]:
    """The shots grouped by recipe, in the order given."""
    groups: list[list[ShotRecord]] = []
    for shot in shots:
        for group in groups:
            if same_recipe(group[0], shot, near):
                group.append(shot)
                break
        else:
            groups.append([shot])
    return [tuple(group) for group in groups]


# --------------------------------------------------------------------------
# What one tasting says
# --------------------------------------------------------------------------


def taste_score(shot: ShotRecord) -> int | None:
    """-2 (very sour) .. +2 (very bitter), or None for a shot without a taste.

    Drying is a step toward over-extracted, except beside sour, where the two
    together are a channeling sign rather than a point on this scale.
    """
    score = taste_offset(shot.taste_axis)
    if shot.astringent:
        score = score or 0
        return score if score < 0 else min(score + 1, 2)
    if score is None and tasted_right(shot):
        return 0
    return score


def clear_complaint(shot: ShotRecord) -> bool:
    """Very sour, very bitter, or bitter and drying: no second cup needed."""
    return abs(taste_score(shot) or 0) >= 2


def quality(shot: ShotRecord) -> float | None:
    """How good the cup was, 1-5, or None for a shot nobody judged.

    A rating beside a complaint does not make the recipe a good one, so a
    complaint caps it.
    """
    if tasted_right(shot):
        return float(shot.rating or value_of("unrated_right_score"))
    if taste_score(shot) is None:
        return None if shot.rating is None else float(shot.rating)
    if clear_complaint(shot):
        return 1.0 if shot.rating is None else min(float(shot.rating), 2.0)
    return 3.0 if shot.rating is None else min(float(shot.rating), 3.0)


# --------------------------------------------------------------------------
# How consistent the taster is
# --------------------------------------------------------------------------


def _noise(
    history: Sequence[ShotRecord],
    read: Callable[[ShotRecord], float | None],
    near: float,
) -> float:
    """Per-tasting scatter, pooled over repeats and shrunk toward the prior."""
    ss, df = 0.0, 0
    for group in group_recipes(history, near):
        values = [v for s in group if (v := read(s)) is not None]
        if len(values) < 2:
            continue
        mean = statistics.fmean(values)
        ss += sum((v - mean) ** 2 for v in values)
        df += len(values) - 1
    prior = value_of("taste_noise_prior")
    weight = value_of("taste_noise_prior_weight")
    return max(
        math.sqrt((ss + weight * prior**2) / (df + weight)),
        value_of("taste_noise_floor"),
    )


def taste_noise(history: Sequence[ShotRecord], near: float = 0.0) -> float:
    """This taster's scatter on the taste scale. Any coffee's repeats count."""
    return _noise(history, taste_score, near)


def rating_noise(history: Sequence[ShotRecord], near: float = 0.0) -> float:
    """This taster's scatter on the quality scale. Any coffee's repeats count."""
    return _noise(history, quality, near)


# --------------------------------------------------------------------------
# What the tastings of one recipe add up to
# --------------------------------------------------------------------------


def _posterior(
    values: Sequence[float], noise: float, prior_mean: float, prior_sd: float
) -> Estimate:
    precision = 1.0 / prior_sd**2 + len(values) / noise**2
    mean = (prior_mean / prior_sd**2 + sum(values) / noise**2) / precision
    return Estimate(mean, 1.0 / precision)


def _disliked(shot: ShotRecord) -> bool:
    """Rated low without saying what was wrong."""
    return taste_score(shot) is None and shot.rating is not None and shot.rating <= 2


def _off(scored: Sequence[tuple[ShotRecord, int]], side: int) -> TasteReading:
    agreeing = [s for s, score in scored if score * side > 0]
    drying = sum(1 for s in agreeing if s.astringent)
    return TasteReading(
        "off",
        side=side,
        drying=side > 0 and drying * 2 >= len(agreeing),
        tastings=len(scored),
        agreeing=len(agreeing),
    )


def _settle(scored: Sequence[tuple[ShotRecord, int]], balanced: int) -> TasteReading:
    """The verdict when more cups will not make it any clearer.

    A taste right at the edge of balanced never gets past the probability
    test, however often it is reported, so after a few cups the majority
    decides -- unless sour and bitter keep taking turns, which no recipe
    change answers.
    """
    n = len(scored)
    counts = {side: sum(1 for _, v in scored if v * side > 0) for side in (-1, 1)}
    side = max(counts, key=lambda s: counts[s])
    if counts[side] * 2 >= n and counts[side] > 2 * counts[-side]:
        return _off(scored, side)
    if balanced * 2 >= n:
        return TasteReading("confirmed", tastings=n)
    return TasteReading("scattered", tastings=n)


def read_taste(
    last: ShotRecord,
    history: Sequence[ShotRecord],
    noise: float,
    near: float = 0.0,
) -> TasteReading:
    """The verdict on the last shot's recipe, from every recent tasting of it."""
    window = timedelta(days=value_of("taste_window_days"))
    pool = [last] + [
        s
        for s in history
        if s is not last
        and same_recipe(last, s, near)
        and (
            s.created_at is None
            or last.created_at is None
            or abs(last.created_at - s.created_at) <= window
        )
    ]
    scored = [(s, score) for s in pool if (score := taste_score(s)) is not None]
    n = len(scored)
    if not n:
        return TasteReading("untasted")

    taste = _posterior(
        [score for _, score in scored], noise, 0.0, value_of("taste_prior_sd")
    )
    curve = statistics.NormalDist(taste.mean, math.sqrt(taste.var))
    edge, sure = value_of("taste_off_threshold"), value_of("taste_confidence")
    sour, bitter = curve.cdf(-edge), 1.0 - curve.cdf(edge)
    if max(sour, bitter) >= sure:
        return _off(scored, 1 if bitter > sour else -1)
    balanced = sum(1 for _, score in scored if score == 0)
    # A low rating gives no direction, but it is no praise either.
    disliked = sum(1 for s in pool if _disliked(s))
    if disliked * 2 >= n + disliked or _disliked(last):
        return TasteReading("untasted" if _disliked(last) else "unclear", tastings=n)
    # Half of them balanced: one sour and one bitter cup average to zero, but
    # that is disagreement, not a balanced coffee.
    if 1.0 - sour - bitter >= sure and balanced * 2 >= n:
        return TasteReading("confirmed", tastings=n)
    if balanced == n:
        return TasteReading("promising", tastings=n)
    if n < value_of("unclear_limit_tastings"):
        return TasteReading("unclear", tastings=n)
    return _settle(scored, balanced)


def estimate_quality(shots: Sequence[ShotRecord], noise: float) -> Estimate | None:
    """How good a recipe is, from all its tastings; None if nobody judged it."""
    values = [q for s in shots if (q := quality(s)) is not None]
    if not values:
        return None
    return _posterior(
        values, noise, value_of("quality_prior_mean"), value_of("quality_prior_sd")
    )


def beats(a: Estimate, b: Estimate) -> bool:
    """Whether ``a`` is better than ``b`` by more than the tasting noise."""
    gap = statistics.NormalDist(a.mean - b.mean, math.sqrt(a.var + b.var))
    return 1.0 - gap.cdf(0.0) >= value_of("quality_confidence")
