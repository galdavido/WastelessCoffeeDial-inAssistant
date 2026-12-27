"""Fit the grind law to the user's own shots.

Pure functions over ShotRecord lists -- no database, no network, so this stays
in the DB-free test path.

Two design choices carry most of the weight here:

* **Theil-Sen, not least squares.** With four to eight shots a single
  mis-logged one (forgot to tare, stopped the timer late) drags an OLS fit
  badly. Theil-Sen takes the median of pairwise slopes and tolerates roughly
  29% bad points, needs no distributional assumptions, and is ten lines of
  stdlib.

* **The slope is a property of the grinder, the intercept of the bean.**
  beta (how much a click moves the time) is fitted across every bean on a
  setup, where data accumulates fastest; delta_bean is a single scalar offset
  per coffee. So one shot on a new bag is immediately useful while beta keeps
  improving globally -- which is the only way this works at the handful of
  shots per bean a real person logs.

Shrinkage starts at 100% prior, which is the correct state for a user who has
logged nothing yet. See docs/science.md#shrinkage.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field

from .brewing import (
    GrinderCaps,
    ShotRecord,
    dose_log,
    dose_term,
    normalised_time,
    prep_incomparable_reason,
    shot_noise,
    value_of,
)


@dataclass(frozen=True)
class Calibration:
    """A fitted (or wholly prior) grind law for one setup."""

    beta: float | None
    beta_source: str  # 'prior' | 'shrunk' | 'none'
    alpha: float | None = None
    delta_bean: float = 0.0
    n_eff: int = 0
    click_span: float = 0.0
    confidence: float = 0.0
    # Every bean on this setup, not just the one asked about: a coffee with no
    # shots of its own is started from the offsets of the ones that resemble it.
    bean_offsets: dict[int, float] = field(default_factory=dict[int, float])
    # How beta was arrived at: beta == w*beta_fitted + (1-w)*beta_prior.
    # Kept so the shrinkage can be shown rather than asserted -- beta_fitted is
    # None when there was no usable fit, or when the one there was disagreed
    # with the physics and was discarded.
    beta_prior_value: float | None = None
    beta_fitted: float | None = None
    shrink_weight: float = 0.0
    kappa: float = 0.0
    # The dose term: ln T_r gains gamma * ln(dose) -- see
    # docs/science.md#dose-term. Shrunk toward the Darcy prior exactly as beta
    # is.
    gamma: float = 0.0
    gamma_prior: float = 0.0
    gamma_fitted: float | None = None
    gamma_weight: float = 0.0
    n_dose_pairs: int = 0
    # The gamma beta's pairs were adjusted with, so a view can rebuild exactly
    # the terms the median was taken of.
    pair_gamma: float = 0.0

    @property
    def is_fitted(self) -> bool:
        return self.beta_source == "shrunk"


@dataclass(frozen=True)
class SlopePair:
    """One candidate pair of shots, and whether it fed the slope.

    Indices are positions in the sequence handed to `theil_sen_pairs()`, so a
    caller that serialises the same sequence can point at the exact shots.
    `rejected` is None for the pairs the median was taken of, and otherwise
    says why this one was left out.
    """

    a_index: int
    b_index: int
    bean_id: int | None
    other_bean_id: int | None
    slope: float | None
    rejected: str | None

    @property
    def used(self) -> bool:
        return self.rejected is None and self.slope is not None


def _dose_log(shot: ShotRecord) -> float:
    return dose_log(shot.dose_g, shot.roast_level_ord)


def theil_sen_pairs(shots: Sequence[ShotRecord], gamma: float = 0.0) -> list[SlopePair]:
    """Every candidate pair, accepted or rejected, with the reason.

    One place decides what counts, so the accepted list and the rejected list
    can never disagree about a pair -- which matters because "why is this pair
    not in the fit?" is the question the whole fit view exists to answer.

    Two kinds of pair are dropped. **Prepared differently** -- a pair whose
    pre-infusion, pause or brew temperature differs measures preparation as
    much as grind, and including it would put that difference into the slope.
    **Different coffees** -- delta_bean is precisely the statement that two
    bags sit at different intercepts, so a cross-bean pair's rise is the grind
    difference *plus* that gap; where one coffee runs faster than the other
    that gap can outweigh the grind term and invert the sign, which makes
    fit_setup discard the whole fit. Beta is still fitted across every bag:
    each coffee contributes its own pairs to the same median.

    Because the estimator is built from pairwise slopes, excluding a pair is
    exactly one term dropped -- no reweighting, no model change.

    Dose is not a reason to drop a pair: its effect is known in form
    (``gamma * ln dose``, docs/science.md#dose-term) and is taken out of the
    rise before dividing by the click difference, so two shots at different
    doses still measure the grinder.
    """
    pairs: list[SlopePair] = []
    usable = [
        (index, shot, normalised_time(shot))
        for index, shot in enumerate(shots)
        if shot.grind_clicks is not None and normalised_time(shot) not in (None, 0)
    ]
    for position, (i, a, tr_a) in enumerate(usable):
        for j, b, tr_b in usable[position + 1 :]:
            if a.grind_clicks is None or b.grind_clicks is None:
                continue
            reason: str | None = None
            if a.grind_clicks == b.grind_clicks:
                # Not a rejection worth reporting: two shots at one setting
                # carry no slope between them by definition.
                continue
            elif a.bean_id != b.bean_id:
                reason = "a different coffee"
            elif tr_a is None or tr_b is None or tr_a <= 0 or tr_b <= 0:
                reason = "no usable time"
            else:
                reason = prep_incomparable_reason(a, b)
            slope = (
                (
                    math.log(tr_b)
                    - math.log(tr_a)
                    - gamma * (_dose_log(b) - _dose_log(a))
                )
                / (b.grind_clicks - a.grind_clicks)
                if reason is None and tr_a and tr_b
                else None
            )
            pairs.append(
                SlopePair(
                    a_index=i,
                    b_index=j,
                    bean_id=a.bean_id,
                    other_bean_id=b.bean_id,
                    slope=slope,
                    rejected=reason,
                )
            )
    return pairs


def theil_sen_terms(shots: Sequence[ShotRecord], gamma: float = 0.0) -> list[SlopePair]:
    """Only the pairs the fit is built from. `theil_sen_comparable()` medians these."""
    return [pair for pair in theil_sen_pairs(shots, gamma) if pair.used]


def theil_sen_comparable(
    shots: Sequence[ShotRecord], gamma: float = 0.0
) -> float | None:
    """The median of the pairwise slopes in `theil_sen_terms()`.

    A median, so a minority of mis-logged shots barely moves it.
    """
    slopes = [
        pair.slope for pair in theil_sen_terms(shots, gamma) if pair.slope is not None
    ]
    if not slopes:
        return None
    return statistics.median(slopes)


def dose_slopes(shots: Sequence[ShotRecord], beta: float) -> list[tuple[float, float]]:
    """Pairwise estimates of gamma: (d ln T_r / d ln dose, d ln dose).

    The same pairs theil_sen_pairs() would accept -- one coffee, prepared the
    same way -- restricted to those whose doses differ by enough to measure.
    Each pair's rise has its grind difference removed with ``beta`` first,
    so a pair need not share a setting to say something about dose.
    """
    min_diff = value_of("dose_pair_min_diff_g")
    usable = [
        (shot, normalised_time(shot))
        for shot in shots
        if shot.grind_clicks is not None
        and shot.dose_g
        and shot.dose_g > 0
        and normalised_time(shot) not in (None, 0)
    ]
    out: list[tuple[float, float]] = []
    for i, (a, tr_a) in enumerate(usable):
        for b, tr_b in usable[i + 1 :]:
            if a.bean_id != b.bean_id or abs(a.dose_g - b.dose_g) < min_diff:
                continue
            if prep_incomparable_reason(a, b) is not None:
                continue
            assert tr_a and tr_b and a.grind_clicks is not None
            assert b.grind_clicks is not None
            rise = math.log(tr_b) - math.log(tr_a)
            rise -= beta * (b.grind_clicks - a.grind_clicks)
            run = _dose_log(b) - _dose_log(a)
            out.append((rise / run, run))
    return out


def fit_gamma(
    shots: Sequence[ShotRecord], beta: float, prior: float
) -> tuple[float, float | None, float, int]:
    """(gamma, gamma_fitted, weight, pairs): the dose exponent, shrunk.

    Weighted by precision, not by counting pairs: a pair's slope carries the
    noise of two shots divided by the gap in ln(dose), so half a gram apart it
    is almost pure noise and four grams apart it is a measurement. The prior
    holds until the pairs together are sharper than it is
    (docs/science.md#dose-fit).

    A fit at or below zero says a heavier dose ran *faster*, which no bed of
    coffee does; like a wrong-signed beta it is discarded rather than trusted.
    """
    slopes = dose_slopes(shots, beta)
    if not slopes:
        return prior, None, 0.0, 0
    fitted = statistics.median(slope for slope, _ in slopes)
    if fitted <= 0:
        return prior, None, 0.0, len(slopes)
    noise, _ = shot_noise(shots)
    information = sum(run**2 for _, run in slopes) / (2.0 * noise**2)
    prior_information = 1.0 / value_of("dose_exponent_prior_sd") ** 2
    weight = information / (information + prior_information)
    return weight * fitted + (1.0 - weight) * prior, fitted, weight, len(slopes)


def _usable(
    shots: Sequence[ShotRecord], gamma: float = 0.0
) -> list[tuple[float, float]]:
    """(clicks, ln T_r - gamma ln dose) for shots that carry both.

    The dose term is taken out here so everything fitted on these points --
    the intercept, the bean offsets -- is the law at the reference dose.
    """
    out: list[tuple[float, float]] = []
    for shot in shots:
        tr = normalised_time(shot)
        if shot.grind_clicks is None or tr is None or tr <= 0:
            continue
        out.append(
            (
                shot.grind_clicks,
                math.log(tr) - dose_term(shot.dose_g, shot.roast_level_ord, gamma),
            )
        )
    return out


def bean_offsets(
    shots: Sequence[ShotRecord],
    alpha: float | None,
    beta: float | None,
    gamma: float = 0.0,
) -> dict[int, float]:
    """The per-bean intercept offset delta_bean, for every bean in `shots`.

    This is the term that makes one coffee sit finer or coarser than another
    on the same grinder at the same target -- see docs/science.md#beta-law. A
    positive offset means the coffee runs slower than the setup's average at a
    given setting, so it wants a coarser dial.

    Shrunk toward zero on the same argument as beta: one shot on a new bag
    should nudge the offset, not define it.
    """
    if alpha is None or not beta:
        return {}

    residuals: dict[int, list[float]] = {}
    for shot in shots:
        tr = normalised_time(shot)
        if shot.bean_id is None or shot.grind_clicks is None or tr is None or tr <= 0:
            continue
        residuals.setdefault(shot.bean_id, []).append(
            math.log(tr)
            - alpha
            - beta * shot.grind_clicks
            - dose_term(shot.dose_g, shot.roast_level_ord, gamma)
        )

    kappa_bean = value_of("kappa_bean")
    return {
        bean_id: (len(rs) / (len(rs) + kappa_bean)) * statistics.median(rs)
        for bean_id, rs in residuals.items()
    }


def slope_fit_ready(n_eff: int, span: float, caps: GrinderCaps) -> bool:
    """Whether there is enough spread in the settings to fit beta at all.

    Below this the slope is the prior and no pair enters a median -- the
    fit view reads the same predicate, so it never draws a fit that did not
    happen. docs/science.md#shrinkage.
    """
    min_span = value_of("min_fit_span_steps") * (caps.step_clicks or 1.0)
    return n_eff >= value_of("min_fit_settings") and span >= min_span


def fit_setup(
    shots: Sequence[ShotRecord],
    caps: GrinderCaps,
    beta_prior_value: float,
    bean_id: int | None = None,
) -> Calibration:
    """Fit the grind law for one setup, shrunk toward the physical prior."""
    # A pump holds the pressure fixed, so Darcy's bed-depth scaling applies.
    # docs/science.md#dose-term.
    gamma_prior = value_of("dose_exponent_prior")

    points = _usable(shots)
    distinct = sorted({clicks for clicks, _ in points})
    # Shots at one setting carry no slope information however many there are.
    n_eff = len(distinct)
    span = (distinct[-1] - distinct[0]) if len(distinct) >= 2 else 0.0

    kappa = value_of("kappa")

    fitted: float | None = None
    pair_gamma = gamma_prior
    if slope_fit_ready(n_eff, span, caps):
        # Only comparable pairs count. There is deliberately no fallback to
        # pooling every pair: this returns None exactly when there is no
        # same-coffee, same-preparation pair to learn from, and pooling then
        # measures the gap between bags (or between preparations) instead of
        # the grinder. The prior is the honest answer in that case.
        # Beta first with the prior dose exponent, then gamma given that beta,
        # then beta again with the gamma actually used. One round is enough:
        # the two terms are nearly orthogonal unless dose and grind moved
        # together, and then no amount of iterating separates them.
        pair_gamma = gamma_prior
        fitted = theil_sen_comparable(shots, pair_gamma)
        if gamma_prior and fitted is not None and fitted * beta_prior_value > 0:
            pair_gamma, *_ = fit_gamma(shots, fitted, gamma_prior)
            fitted = theil_sen_comparable(shots, pair_gamma)
        # A fit whose sign disagrees with the physics is not a better estimate
        # of the slope -- it is the channeling signature. Discard it and let
        # the guardrail in brewing.finest_useful_clicks deal with it.
        if fitted is not None and fitted * beta_prior_value <= 0:
            fitted = None

    if fitted is None:
        beta, source, weight = beta_prior_value, "prior", 0.0
    else:
        weight = n_eff / (n_eff + kappa)
        beta = weight * fitted + (1.0 - weight) * beta_prior_value
        source = "shrunk"

    gamma, gamma_fitted, gamma_weight, n_dose_pairs = gamma_prior, None, 0.0, 0
    if gamma_prior:
        gamma, gamma_fitted, gamma_weight, n_dose_pairs = fit_gamma(
            shots, beta, gamma_prior
        )

    alpha = None
    points = _usable(shots, gamma)
    if points and beta:
        alpha = statistics.median(y - beta * x for x, y in points)

    offsets = bean_offsets(shots, alpha, beta, gamma)
    delta = offsets.get(bean_id, 0.0) if bean_id is not None else 0.0

    confidence = weight * min(1.0, n_eff / 8.0)

    return Calibration(
        beta=beta,
        beta_source=source,
        alpha=alpha,
        delta_bean=delta,
        n_eff=n_eff,
        click_span=span,
        confidence=round(confidence, 2),
        bean_offsets=offsets,
        beta_prior_value=beta_prior_value,
        beta_fitted=fitted,
        shrink_weight=weight,
        kappa=kappa,
        gamma=gamma,
        gamma_prior=gamma_prior,
        gamma_fitted=gamma_fitted,
        gamma_weight=gamma_weight,
        n_dose_pairs=n_dose_pairs,
        pair_gamma=pair_gamma,
    )


def confidence_label(calibration: Calibration) -> str:
    """Plain-language confidence, shown next to the numbers.

    Saying "based on general guidance, not your history" when that is the
    truth matters more than sounding certain.
    """
    c = calibration.confidence
    # Zero confidence also means "slope still the prior", which happens long
    # after the first shot (two coffees, no comparable pair). Only say "first
    # shot" when there is truly nothing measured on this setup yet.
    if c <= 0.0 and calibration.n_eff == 0:
        return "First shot - this is a starting bracket to measure from"
    if c < 0.3:
        return "Low - based on general guidance rather than your own shots"
    if c < 0.6:
        return f"Medium - learning from {calibration.n_eff} settings on this setup"
    return (
        f"Good - calibrated to your grinder across {calibration.n_eff} "
        f"different settings"
    )
