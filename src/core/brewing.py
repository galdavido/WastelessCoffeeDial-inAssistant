"""Deterministic brewing engine: constants, derived metrics and target bands.

Pure domain logic. This module must not import SQLAlchemy, the database, or
the Gemini client -- it has to stay importable with no database and no network
so it is covered by the DB-free test path, and so the numbers it produces can
never come from a language model.

Every numeric constant lives in CONSTANTS with a `kind` and an `anchor` into
docs/science.md; tests/test_science_doc.py enforces that the anchors resolve.
See docs/science.md for the derivations and the honest limits.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal, NamedTuple

TasteAxis = Literal["very_sour", "sour", "balanced", "bitter", "very_bitter"]
ConstantKind = Literal["PHYSICS", "LITERATURE", "CALIBRATED", "HEURISTIC"]
# Where a recipe's numbers came from. "history" and "calibrated" mean a
# correction to this coffee's own last shot; "setup_law" means the coffee is
# new and the dial was solved from the grinder's fitted law instead.
Basis = Literal["prior", "history", "calibrated", "setup_law"]
# A deliberate step taken from the coffee's own taste memory (core.next_step).
Step = Literal["return_to_best", "experiment"]

# Taste axis as a signed scale, so "how far from balanced, and which way" is
# arithmetic rather than a chain of if-statements.
TASTE_SCALE: dict[str, int] = {
    "very_sour": -2,
    "sour": -1,
    "balanced": 0,
    "bitter": 1,
    "very_bitter": 2,
}


@dataclass(frozen=True)
class Constant:
    """A number with provenance. See docs/science.md for what each kind means."""

    value: float
    unit: str
    kind: ConstantKind
    anchor: str
    note: str = ""


CONSTANTS: dict[str, Constant] = {
    # --- physics ---------------------------------------------------------
    "kozeny_carman_exponent": Constant(
        2.0,
        "dimensionless",
        "PHYSICS",
        "#kozeny",
        "k proportional to d^2; used only for the local slope, never absolutely",
    ),
    "kozeny_carman_denominator": Constant(180.0, "dimensionless", "PHYSICS", "#kozeny"),
    # --- literature: espresso -------------------------------------------
    "ratio_aim": Constant(2.0, "ratio", "LITERATURE", "#ratio-espresso"),
    "ratio_lo": Constant(1.8, "ratio", "LITERATURE", "#ratio-espresso"),
    "ratio_hi": Constant(2.5, "ratio", "LITERATURE", "#ratio-espresso"),
    "time_lo": Constant(25.0, "s", "LITERATURE", "#ratio-espresso"),
    "time_hi": Constant(30.0, "s", "LITERATURE", "#ratio-espresso"),
    "temp_lo": Constant(90.5, "C", "LITERATURE", "#ratio-espresso"),
    "temp_hi": Constant(96.0, "C", "LITERATURE", "#ratio-espresso"),
    # --- literature: other ------------------------------------------------
    "degas_rest_days": Constant(7.0, "days", "LITERATURE", "#degassing"),
    "temp_light_lo": Constant(94.0, "C", "LITERATURE", "#temp-by-roast"),
    "temp_light_hi": Constant(96.0, "C", "LITERATURE", "#temp-by-roast"),
    "temp_medium_lo": Constant(92.0, "C", "LITERATURE", "#temp-by-roast"),
    "temp_medium_hi": Constant(94.0, "C", "LITERATURE", "#temp-by-roast"),
    "temp_dark_lo": Constant(90.5, "C", "LITERATURE", "#temp-by-roast"),
    "temp_dark_hi": Constant(92.5, "C", "LITERATURE", "#temp-by-roast"),
    # --- calibrated -------------------------------------------------------
    "d_ref_um": Constant(300.0, "um", "CALIBRATED", "#beta-prior"),
    "beta_prior_unknown_grinder": Constant(
        -0.06,
        "per_click",
        "CALIBRATED",
        "#beta-prior",
        "used when um-per-click is unknown; confidence is capped low",
    ),
    "k6_um_per_click": Constant(16.0, "um", "CALIBRATED", "#k6-caps"),
    # --- heuristics -------------------------------------------------------
    "dose_exponent_prior": Constant(
        2.0,
        "exponent",
        "PHYSICS",
        "#dose-term",
        "T_r scales as dose^2 at a fixed ratio: Darcy's time goes with volume "
        "times bed depth, and both go with dose",
    ),
    "dose_reference_g": Constant(
        18.0,
        "g",
        "HEURISTIC",
        "#dose-fit",
        "the dose the law's intercept is quoted at; a centring choice that "
        "changes no prediction",
    ),
    "kappa": Constant(4.0, "shots", "HEURISTIC", "#shrinkage"),
    "kappa_bean": Constant(2.0, "shots", "HEURISTIC", "#shrinkage"),
    "dose_exponent_prior_sd": Constant(
        0.5,
        "exponent",
        "HEURISTIC",
        "#dose-fit",
        "how far the true dose exponent may plausibly sit from the prior; sets how "
        "precise the dose pairs must be before they move it",
    ),
    "dose_pair_min_diff_g": Constant(
        0.5,
        "g",
        "HEURISTIC",
        "#dose-fit",
        "dose difference below which a pair says nothing measurable about dose "
        "-- the scale and basket are not that repeatable",
    ),
    "similarity_roast": Constant(0.25, "weight", "HEURISTIC", "#similarity"),
    "similarity_process": Constant(0.15, "weight", "HEURISTIC", "#similarity"),
    "similarity_origin": Constant(0.10, "weight", "HEURISTIC", "#similarity"),
    "similarity_freshness": Constant(0.10, "weight", "HEURISTIC", "#similarity"),
    "bean_offset_floor": Constant(
        0.25,
        "score",
        "HEURISTIC",
        "#similarity",
        "bean similarity tops out at 0.60; below this an offset is not worth borrowing",
    ),
    "roast_time_modifier_s": Constant(1.0, "s", "HEURISTIC", "#roast-time-modifier"),
    "min_fit_settings": Constant(
        3.0,
        "settings",
        "HEURISTIC",
        "#shrinkage",
        "distinct grind settings before beta is fitted at all",
    ),
    "min_fit_span_steps": Constant(
        3.0,
        "steps",
        "HEURISTIC",
        "#shrinkage",
        "grinder steps the settings must span before beta is fitted",
    ),
    "fresh_band_widening": Constant(2.0, "factor", "HEURISTIC", "#fresh-band"),
    "fresh_correction_damping": Constant(0.5, "factor", "HEURISTIC", "#fresh-band"),
    "channeling_variance_ratio": Constant(
        2.0, "ratio", "HEURISTIC", "#channeling-detection"
    ),
    "channeling_min_shots": Constant(
        6.0, "shots", "HEURISTIC", "#channeling-detection"
    ),
    "max_steps_finer_than_best": Constant(
        2.0, "steps", "HEURISTIC", "#channeling-detection"
    ),
    "max_move_fraction": Constant(
        0.25, "fraction", "HEURISTIC", "#channeling-detection"
    ),
    "channeling_noise_z": Constant(
        2.0,
        "sigmas",
        "HEURISTIC",
        "#channeling-detection",
        "how far past the shot-to-shot noise a finer shot must fall short of "
        "its expected slowdown before it counts as a channeling sign",
    ),
    "channeling_confirming_signs": Constant(
        2.0,
        "signs",
        "HEURISTIC",
        "#channeling-detection",
        "independent channeling signs (different shots or kinds) needed before "
        "the floor stops the grinder rather than warning",
    ),
    "shot_noise_prior": Constant(
        0.12,
        "ln T_r",
        "HEURISTIC",
        "#deadband",
        "per-shot scatter of ln T_r at one setting before any replicates: about "
        "+-3.5 s on a 28 s shot, the Espresso Protocol's tolerance",
    ),
    "shot_noise_prior_weight": Constant(
        2.0,
        "df",
        "HEURISTIC",
        "#deadband",
        "replicate degrees of freedom at which the measured scatter and the "
        "prior weigh equally",
    ),
    "unrated_right_score": Constant(
        4.0,
        "rating",
        "HEURISTIC",
        "#best-shot",
        "what a shot that tasted right but was not rated counts as when a "
        "coffee's settings are compared",
    ),
    "top_rating": Constant(
        4.5,
        "rating",
        "HEURISTIC",
        "#best-shot",
        "a recipe whose good cups average this has nothing left to search for",
    ),
    "fair_trial_tastings": Constant(
        2.0,
        "tastings",
        "HEURISTIC",
        "#best-shot",
        "what a recipe gets to beat the best, plus one while it looks better; "
        "this is what makes the search end",
    ),
    "too_fine_step_um": Constant(
        5.0,
        "um",
        "HEURISTIC",
        "#dial-resolution",
        "a dial step smaller than this is a reading precision, not a move worth "
        "making: no single cup can tell it from the one before",
    ),
    "useful_move_um": Constant(
        10.0,
        "um",
        "HEURISTIC",
        "#dial-resolution",
        "what counts as one step on a dial that resolves finer than that",
    ),
    "experiment_steps": Constant(
        1.0,
        "steps",
        "HEURISTIC",
        "#best-shot",
        "how far the experiment moves the grind from a good setting",
    ),
    "taste_noise_prior": Constant(
        0.8,
        "scale steps",
        "HEURISTIC",
        "#taste-noise",
        "how far one tasting, or one rating, lands from what this taster "
        "would say of the same recipe on average",
    ),
    "taste_noise_prior_weight": Constant(
        8.0,
        "df",
        "HEURISTIC",
        "#taste-noise",
        "repeat tastings at which the measured scatter and the prior weigh equally",
    ),
    "taste_noise_floor": Constant(
        0.5,
        "scale steps",
        "HEURISTIC",
        "#taste-noise",
        "agreement on a five-step scale never proves a taster has no noise",
    ),
    "taste_prior_sd": Constant(
        1.0,
        "taste steps",
        "HEURISTIC",
        "#taste-noise",
        "how far from balanced a recipe may plausibly sit before any tasting",
    ),
    "taste_off_threshold": Constant(
        0.5,
        "taste steps",
        "HEURISTIC",
        "#taste-noise",
        "where balanced ends and sour or bitter begins",
    ),
    "taste_confidence": Constant(
        0.65,
        "probability",
        "HEURISTIC",
        "#taste-noise",
        "how sure the taste must be before it moves or settles a recipe",
    ),
    "taste_window_days": Constant(
        14.0,
        "days",
        "HEURISTIC",
        "#taste-noise",
        "tastings further apart than this describe a different, older coffee",
    ),
    "ratio_band_tolerance": Constant(
        0.05,
        "ratio",
        "HEURISTIC",
        "#taste-noise",
        "how far past the ratio band still counts as inside it: under a gram, "
        "which is what a kitchen scale and the last drips are worth",
    ),
    "unclear_limit_tastings": Constant(
        5.0,
        "tastings",
        "HEURISTIC",
        "#taste-noise",
        "tastings after which an unclear recipe is settled by the majority",
    ),
    "recipe_ratio_tolerance": Constant(
        0.1,
        "ratio",
        "HEURISTIC",
        "#taste-noise",
        "yields this close are one recipe; the taste lever moves further",
    ),
    "recipe_temp_tolerance_c": Constant(
        0.5,
        "C",
        "HEURISTIC",
        "#taste-noise",
        "temperatures this close are one recipe; the taste lever moves 1 C",
    ),
    "quality_prior_mean": Constant(
        3.5,
        "rating",
        "HEURISTIC",
        "#taste-noise",
        "what an untasted recipe is assumed to be worth",
    ),
    "quality_prior_sd": Constant(
        1.0,
        "rating",
        "HEURISTIC",
        "#taste-noise",
        "how widely recipes differ in quality",
    ),
    "quality_confidence": Constant(
        0.85,
        "probability",
        "HEURISTIC",
        "#taste-noise",
        "how sure one recipe must be of being better before it displaces another",
    ),
    "temp_tolerance_c": Constant(
        1.0,
        "C",
        "HEURISTIC",
        "#temp-covariate",
        "brew-temperature difference beyond which two shots stop being "
        "comparable as grind evidence",
    ),
    "prep_tolerance_s": Constant(
        2.0,
        "s",
        "HEURISTIC",
        "#preinfusion",
        "pre-infusion/pause difference beyond which two shots stop being "
        "comparable as grind evidence",
    ),
    "preinfusion_channeling_relief": Constant(
        1.0,
        "steps",
        "HEURISTIC",
        "#preinfusion",
        "grinder steps of extra fineness a consistently pre-infused puck tolerates",
    ),
    "preinfusion_min_for_relief_s": Constant(4.0, "s", "HEURISTIC", "#preinfusion"),
    "resistance_disagreement_ratio": Constant(
        1.6,
        "ratio",
        "HEURISTIC",
        "#preinfusion",
        "gap between pull-time and time-to-pressure resistance beyond which "
        "the cause is prep rather than grind",
    ),
    "min_shots_for_prep_advice": Constant(8.0, "shots", "HEURISTIC", "#preinfusion"),
    "preinfusion_experiment_step_s": Constant(
        3.0,
        "s",
        "HEURISTIC",
        "#preinfusion",
        "how much longer the pre-infusion experiment pre-infuses for; larger "
        "than prep_tolerance_s on purpose, so the experiment's shots are not "
        "compared against the old ones as grind evidence",
    ),
    "min_shots_at_new_prep": Constant(
        3.0,
        "shots",
        "HEURISTIC",
        "#preinfusion",
        "shots to gather at the longer pre-infusion before comparing it "
        "against the old duration",
    ),
    "cameron_dose_reduction": Constant(
        0.20,
        "fraction",
        "HEURISTIC",
        "#dose-reduction",
        "how much less coffee the use-less-coffee suggestion proposes; Cameron "
        "et al. went to 25%",
    ),
    "cameron_min_channeled_shots": Constant(
        2.0,
        "shots",
        "HEURISTIC",
        "#dose-reduction",
        "shots of one coffee at one dose showing a channeling sign before the "
        "suggestion is made -- once can be a bad puck",
    ),
    "dose_min_g": Constant(12.0, "g", "HEURISTIC", "#limits"),
    "dose_max_g": Constant(22.0, "g", "HEURISTIC", "#limits"),
    # How many grams of each roast fill a basket to the same depth, as a
    # fraction of its nominal size. A darker roast has expanded more and is
    # less dense, so the same depth weighs less. Used for the starting dose
    # and to turn grams into bed depth in the dose term.
    "starting_fill_light": Constant(1.03, "fraction", "HEURISTIC", "#starting-dose"),
    "starting_fill_medium": Constant(0.97, "fraction", "HEURISTIC", "#starting-dose"),
    "starting_fill_medium_dark": Constant(
        0.94, "fraction", "HEURISTIC", "#starting-dose"
    ),
    "starting_fill_dark": Constant(0.92, "fraction", "HEURISTIC", "#starting-dose"),
    "starting_reference_basket_g": Constant(
        18.0,
        "g",
        "HEURISTIC",
        "#starting-dose",
        "the basket the fills are applied to when the brewer's is not recorded",
    ),
    "basket_fill_lo": Constant(0.75, "fraction", "HEURISTIC", "#limits"),
    "basket_fill_hi": Constant(1.05, "fraction", "HEURISTIC", "#limits"),
}


def value_of(name: str) -> float:
    """Look up a constant's value. Fails loudly on an undeclared name."""
    return CONSTANTS[name].value


# --------------------------------------------------------------------------
# Hardware capability and shot records
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class GrinderCaps:
    """What the grinder can physically do.

    All optional: when the range is unknown the engine abstains from
    recommending a click number rather than guessing one.
    """

    min_clicks: float | None = None
    max_clicks: float | None = None
    step_clicks: float = 1.0
    um_per_click: float | None = None
    finer_direction: Literal["lower_is_finer", "higher_is_finer"] = "lower_is_finer"

    @property
    def move_clicks(self) -> float:
        """What "one step" of advice means -- docs/science.md#dial-resolution.

        Usually the dial's own step. A stepless grinder read to a tenth can be
        set far more finely than a cup can show, so there it is the distance
        that makes a difference, while ``step_clicks`` stays what a setting is
        rounded to.
        """
        um = (self.um_per_click or 0.0) * self.step_clicks
        if um <= 0 or um >= value_of("too_fine_step_um"):
            return self.step_clicks
        return round(value_of("useful_move_um") / um) * self.step_clicks

    @property
    def has_range(self) -> bool:
        return self.min_clicks is not None and self.max_clicks is not None

    @property
    def finer_sign(self) -> int:
        """+1 if increasing the dial makes it finer, -1 if decreasing does."""
        return 1 if self.finer_direction == "higher_is_finer" else -1


@dataclass(frozen=True)
class MachineCaps:
    basket_size_g: float | None = None
    temp_min_c: float | None = None
    temp_max_c: float | None = None
    temp_controllable: bool = False


@dataclass(frozen=True)
class ShotRecord:
    """One measured espresso shot. Only 'measured' rows belong here."""

    dose_g: float
    setup_id: int | None = None
    bean_id: int | None = None
    grind_clicks: float | None = None
    yield_g: float | None = None
    time_s: float | None = None
    taste_axis: TasteAxis | None = None
    astringent: bool | None = None
    brew_temp_c: float | None = None
    rating: int | None = None
    days_since_roast: int | None = None
    created_at: datetime | None = None
    # Pre-infusion duration and the rest before the pull. Deliberately not
    # part of time_s -- see docs/science.md#preinfusion. They are covariates:
    # two shots are only comparable as grind evidence if these match.
    preinfusion_s: float | None = None
    pause_s: float | None = None
    # The coffee's roast, 1 (light) .. 5 (dark). The dose term reads it: a
    # darker, less dense roast fills the basket at fewer grams, so grams alone
    # misstate the bed depth (docs/science.md#dose-term).
    roast_level_ord: int | None = None


Verdict = Literal["off", "confirmed", "promising", "unclear", "scattered", "untasted"]


@dataclass(frozen=True)
class TasteReading:
    """What the tastings of one recipe add up to -- docs/science.md#taste-noise."""

    verdict: Verdict
    # -1 sour, +1 bitter; 0 unless the verdict is "off".
    side: int = 0
    # At least half of the bitter-side tastings were drying too.
    drying: bool = False
    tastings: int = 0
    # How many of the tastings were on `side`.
    agreeing: int = 0


@dataclass(frozen=True)
class Target:
    """The espresso target band."""

    ratio_lo: float
    ratio_hi: float
    ratio_aim: float
    time_lo: float
    time_hi: float
    temp_lo: float
    temp_hi: float

    @property
    def tr_lo(self) -> float:
        """Target band expressed as normalised time. See docs/science.md#normalised-time."""
        return self.time_lo / self.ratio_aim

    @property
    def tr_hi(self) -> float:
        return self.time_hi / self.ratio_aim


ESPRESSO = Target(
    value_of("ratio_lo"),
    value_of("ratio_hi"),
    value_of("ratio_aim"),
    value_of("time_lo"),
    value_of("time_hi"),
    value_of("temp_lo"),
    value_of("temp_hi"),
)


def target_for(roast_level_ord: int | None = None) -> Target:
    """The espresso target band, its time moved for the coffee's roast.

    See `for_roast`.
    """
    return for_roast(ESPRESSO, roast_level_ord)


def for_roast(target: Target, roast_level_ord: int | None) -> Target:
    """The time band moved for this coffee's roast. docs/science.md#roast-time-modifier.

    Lighter roasts a touch longer, darker a touch shorter, split at the same
    roast levels as the temperature bands. An unknown roast keeps the band as
    it is.
    """
    if roast_level_ord is None:
        return target
    step = value_of("roast_time_modifier_s")
    if roast_level_ord <= 2:
        shift = step
    elif roast_level_ord >= 4:
        shift = -step
    else:
        return target
    return replace(
        target, time_lo=target.time_lo + shift, time_hi=target.time_hi + shift
    )


# --------------------------------------------------------------------------
# Derived metrics -- arithmetic on measurements, no inference
# --------------------------------------------------------------------------


def brew_ratio(shot: ShotRecord) -> float | None:
    """Beverage out per dry gram."""
    if shot.dose_g <= 0 or shot.yield_g is None or shot.yield_g <= 0:
        return None
    return shot.yield_g / shot.dose_g


def ratio_in_band(ratio: float, target: Target) -> bool:
    """Inside the ratio band, give or take what a scale can tell."""
    slack = value_of("ratio_band_tolerance")
    return target.ratio_lo - slack <= ratio <= target.ratio_hi + slack


def longer_ratio(target: Target) -> float:
    """Where the sour lever takes the ratio."""
    return min(target.ratio_aim * 1.15, target.ratio_hi)


def shorter_ratio(target: Target) -> float:
    """Where the bitter lever takes the ratio."""
    return max(target.ratio_aim * 0.9, target.ratio_lo)


def recipe_ratio(shot: ShotRecord) -> float | None:
    """The ratio this shot was meant to have -- docs/science.md#taste-noise.

    Nobody stops a shot on the gram, so a ratio close to one the engine itself
    recommends counts as that one. Repeating the measured yield instead would
    carry each shot's overshoot into the next target. Any other ratio is the
    user's own and is kept.
    """
    ratio = brew_ratio(shot)
    if ratio is None:
        return None
    meant = (shorter_ratio(ESPRESSO), ESPRESSO.ratio_aim, longer_ratio(ESPRESSO))
    nearest = min(meant, key=lambda m: abs(m - ratio))
    if abs(nearest - ratio) <= value_of("recipe_ratio_tolerance"):
        return nearest
    return ratio


def normalised_time(shot: ShotRecord) -> float | None:
    """T_r = time / brew_ratio -- see docs/science.md#normalised-time.

    Shot time alone is not comparable across ratios; this is.
    """
    ratio = brew_ratio(shot)
    if ratio is None or ratio <= 0 or not shot.time_s or shot.time_s <= 0:
        return None
    return shot.time_s / ratio


def taste_offset(taste: TasteAxis | None) -> int | None:
    """Signed distance from balanced: negative sour, positive bitter."""
    return None if taste is None else TASTE_SCALE[taste]


# --------------------------------------------------------------------------
# The grind law
# --------------------------------------------------------------------------


def beta_prior(caps: GrinderCaps) -> float:
    """d ln(T_r) / d click, from Darcy + Kozeny-Carman. See docs/science.md#beta-law."""
    if caps.um_per_click is None:
        # Magnitude only; the dial direction supplies the sign, as below.
        return abs(value_of("beta_prior_unknown_grinder")) * caps.finer_sign
    d_ref = value_of("d_ref_um")
    exponent = value_of("kozeny_carman_exponent")
    magnitude = exponent * caps.um_per_click / d_ref
    # Sign follows the dial: on a 'lower_is_finer' grinder, turning the number
    # up coarsens the grind and shortens T_r, so beta is negative. On a
    # 'higher_is_finer' grinder it is positive. finer_sign encodes exactly that.
    return magnitude * caps.finer_sign


def cold_start_clicks(caps: GrinderCaps) -> float | None:
    """Where to start on a grinder we have never measured a shot on.

    Hand grinders are zeroed at burr contact, so the dial reads out roughly
    linearly in particle diameter and clicks ~= d / (um per click). For a
    16 um/click grinder that puts espresso near 19 clicks -- which is a
    physical estimate, and lands inside the published espresso range for such
    grinders.

    The midpoint of the hardware range is *not* a substitute: that range spans
    espresso to French press, so its centre is far too coarse. Without
    um_per_click there is no way to locate the dial, so this returns None and
    the caller abstains rather than guessing. See docs/science.md#cold-start.
    """
    if caps.um_per_click is None or caps.um_per_click <= 0:
        return None
    d_ref = value_of("d_ref_um")
    estimate = d_ref / caps.um_per_click
    if caps.finer_sign > 0:
        # On a higher-is-finer dial the scale runs the other way.
        if caps.max_clicks is None:
            return None
        estimate = caps.max_clicks - estimate
    if caps.min_clicks is not None:
        estimate = max(estimate, caps.min_clicks)
    if caps.max_clicks is not None:
        estimate = min(estimate, caps.max_clicks)
    return snap_to_step(estimate, caps)


def solve_grind(
    current_clicks: float,
    tr_observed: float,
    tr_target: float,
    beta: float,
) -> float:
    """The one correction the engine makes. See docs/science.md#beta-law.

    c* = c + (ln T_r_target - ln T_r_observed) / beta
    """
    if tr_observed <= 0 or tr_target <= 0 or beta == 0:
        return current_clicks
    return current_clicks + (math.log(tr_target) - math.log(tr_observed)) / beta


# Roast ordinal -> the CONSTANTS entry for how full a basket that roast fills
# at a given weight. docs/science.md#starting-dose.
ROAST_FILL: dict[int, str] = {
    1: "starting_fill_light",
    2: "starting_fill_light",
    3: "starting_fill_medium",
    4: "starting_fill_medium_dark",
    5: "starting_fill_dark",
}


def roast_fill(roast_level_ord: int | None) -> float:
    """Grams of this roast that fill a basket, per gram of nominal size.

    1.0 for an unknown roast: no correction, which is what the law did before
    it knew about roast density.
    """
    name = ROAST_FILL.get(roast_level_ord) if roast_level_ord is not None else None
    return value_of(name) if name else 1.0


def dose_log(dose_g: float | None, roast_level_ord: int | None = None) -> float:
    """ln(bed depth), relative to a full reference basket. docs/science.md#dose-term.

    Darcy's term is the bed *depth*, and grams are only a proxy for it. A
    dark roast is less dense, so it fills the basket at fewer grams:
    dividing by the roast's fill turns grams into depth. Centred on the
    reference dose so alpha stays the intercept at an ordinary bed rather
    than at 1 g, and 0 for a missing dose -- "assume the reference", which is
    what the law meant before it had a dose term.
    """
    if not dose_g or dose_g <= 0:
        return 0.0
    full = value_of("dose_reference_g") * roast_fill(roast_level_ord)
    return math.log(dose_g / full)


def dose_term(dose_g: float | None, roast_level_ord: int | None, gamma: float) -> float:
    """The law's whole dose contribution to ln T_r. docs/science.md#dose-term.

    ``gamma * ln D`` for depth plus ``ln fill(roast)``: T_r = dose / flow, so
    a lighter dose at the *same* depth still makes a smaller drink at the same
    ratio, and a shorter shot. Within one coffee the second term is a constant
    and cancels; across roasts it is the part of the dose that is not depth.
    Zero when gamma is zero: the dose term is switched off.
    """
    if not gamma or not dose_g or dose_g <= 0:
        return 0.0
    return gamma * dose_log(dose_g, roast_level_ord) + math.log(
        roast_fill(roast_level_ord)
    )


def clicks_for_target(
    alpha: float | None,
    beta: float | None,
    tr_target: float,
    delta_bean: float = 0.0,
    gamma: float = 0.0,
    dose_g: float | None = None,
    roast_level_ord: int | None = None,
) -> float | None:
    """Where to set the dial for a coffee with no shots of its own.

    Solves docs/science.md#beta-law for c rather than correcting from a
    measured shot:

        c = (ln T_r_target - alpha - delta_bean - dose_term) / beta

    This is the honest answer for a new bag on a calibrated setup. Correcting
    from the last shot would be correcting from a *different* coffee, which is
    what made every bean on a setup come back with the same number.

    Returns None when the setup has no fitted intercept or no slope -- a
    grinder nothing has been measured on -- so the caller can fall back
    to the cold start instead of solving with a term it does not have.
    """
    if alpha is None or not beta or tr_target <= 0:
        return None
    offset = dose_term(dose_g, roast_level_ord, gamma)
    return (math.log(tr_target) - alpha - delta_bean - offset) / beta


def snap_to_step(clicks: float, caps: GrinderCaps) -> float:
    """Round to something the grinder can actually be set to."""
    step = caps.step_clicks or 1.0
    if step <= 0:
        return clicks
    # Rounded again, because 267 * 0.1 is 26.700000000000003.
    return round(round(clicks / step) * step, 3)


def prep_comparable(a: ShotRecord, b: ShotRecord) -> bool:
    """Can these two shots be compared as evidence about grind?

    Only if they were prepared the same way. A shot with longer pre-infusion
    arrives at full pressure with the bed already saturated and runs faster
    once pulling, so comparing it against a shorter one attributes a
    preparation difference to the grinder.

    That is not merely noise: a finer shot that ran *faster* is exactly the
    channeling fingerprint, so an unrecorded pre-infusion difference can fake
    it and make the engine refuse to go finer for no reason. See
    docs/science.md#preinfusion.

    Unknown on either side counts as comparable -- otherwise nothing would
    ever be comparable for a user who does not record it.
    """
    return prep_incomparable_reason(a, b) is None


def prep_incomparable_reason(a: ShotRecord, b: ShotRecord) -> str | None:
    """Why these two shots cannot be compared, or None if they can.

    The same rule as prep_comparable(), which delegates here, so the reason
    shown to a user can never disagree with the decision the fit acted on.
    """
    tolerance = value_of("prep_tolerance_s")
    for label, lhs, rhs in (
        ("pre-infusion", a.preinfusion_s, b.preinfusion_s),
        ("pause before the pull", a.pause_s, b.pause_s),
    ):
        if lhs is not None and rhs is not None and abs(lhs - rhs) > tolerance:
            return f"{label} differs by more than {tolerance:g} s"

    # Temperature is a covariate for the same reason. Hotter water is less
    # viscous and extracts faster, so it shortens the shot and shifts the
    # taste independently of the grind. Comparing shots pulled at different
    # temperatures puts that difference into the grind slope.
    temp_tolerance = value_of("temp_tolerance_c")
    if (
        a.brew_temp_c is not None
        and b.brew_temp_c is not None
        and abs(a.brew_temp_c - b.brew_temp_c) > temp_tolerance
    ):
        return f"brew temperature differs by more than {temp_tolerance:g} C"
    return None


def is_finer(a: float, b: float, caps: GrinderCaps) -> bool:
    """True when setting `a` grinds finer than setting `b` on this grinder."""
    return (a - b) * caps.finer_sign > 0


def finer_by(clicks: float, steps: float, caps: GrinderCaps) -> float:
    """The setting `steps` useful moves finer than `clicks`."""
    return clicks + steps * caps.move_clicks * caps.finer_sign


# --------------------------------------------------------------------------
# The anti-channeling floor -- docs/science.md#cameron
# --------------------------------------------------------------------------


def shot_noise(history: Sequence[ShotRecord]) -> tuple[float, int]:
    """Per-shot scatter of ln(T_r) at one setting, and its degrees of freedom.

    Pooled from repeat shots -- the same coffee, grind and dose, prepared the
    same way -- and shrunk toward a prior, because a home history rarely has enough
    replicates to stand alone (docs/science.md#deadband). Returns the standard
    deviation and how many degrees of freedom the history contributed.
    """
    groups: list[list[ShotRecord]] = []
    for s in history:
        if s.grind_clicks is None or not normalised_time(s):
            continue
        for g in groups:
            ref = g[0]
            if (
                ref.bean_id == s.bean_id
                and ref.grind_clicks == s.grind_clicks
                and abs(ref.dose_g - s.dose_g) < value_of("dose_pair_min_diff_g")
                and prep_comparable(ref, s)
            ):
                g.append(s)
                break
        else:
            groups.append([s])
    ss, df = 0.0, 0
    for g in groups:
        if len(g) < 2:
            continue
        logs = [math.log(normalised_time(s) or 1.0) for s in g]
        mean = statistics.fmean(logs)
        ss += sum((x - mean) ** 2 for x in logs)
        df += len(g) - 1
    prior = value_of("shot_noise_prior")
    weight = value_of("shot_noise_prior_weight")
    return math.sqrt((ss + weight * prior**2) / (df + weight)), df


@dataclass(frozen=True)
class ChannelingSign:
    """One piece of evidence that flow has gone inhomogeneous.

    ``clicks`` is the floor the sign implies; ``shot`` the shot it marks, or
    None for the spread trigger, which is a property of a group of shots.
    """

    clicks: float
    kind: str
    reason: str
    shot: ShotRecord | None = None


def channeling_signs(
    history: Sequence[ShotRecord],
    caps: GrinderCaps,
    target: Target | None = None,
    beta: float | None = None,
    gamma: float = 0.0,
) -> list[ChannelingSign]:
    """Every channeling sign in this history -- docs/science.md#cameron.

    None of these is proof on its own: shot time stays monotonic in grind
    through the clogged regime (Cameron 2020), and a single shot carries
    several clicks of noise. So each comparison is made against that noise,
    and finest_useful_clicks() only lets the signs stop the grinder when two
    independent ones agree.
    """
    signs: list[ChannelingSign] = []
    measured = [
        s
        for s in history
        if s.grind_clicks is not None and normalised_time(s) is not None
    ]
    sigma, _ = shot_noise(measured)
    # Two shots each carry sigma, so their difference carries sigma * sqrt 2.
    threshold = value_of("channeling_noise_z") * sigma * math.sqrt(2.0)

    # 1. A finer shot that ran faster than the law says it should. Under
    #    homogeneous flow a finer grind is slower by beta per click, and a
    #    heavier dose by gamma * ln(dose); a shot that fell short of that by
    #    more than the noise bypassed the bed.
    for a in measured:
        for b in measured:
            if a is b or a.grind_clicks is None or b.grind_clicks is None:
                continue
            if not is_finer(a.grind_clicks, b.grind_clicks, caps):
                continue
            # Only compare shots prepared the same way. Otherwise a longer
            # pre-infusion -- which saturates the bed and speeds up the pull --
            # is mistaken for channeling.
            if not prep_comparable(a, b):
                continue
            tr_a, tr_b = normalised_time(a), normalised_time(b)
            if not tr_a or not tr_b:
                continue
            expected = (beta or 0.0) * (a.grind_clicks - b.grind_clicks)
            if gamma and a.dose_g > 0 and b.dose_g > 0:
                expected += gamma * math.log(a.dose_g / b.dose_g)
            observed = math.log(tr_a) - math.log(tr_b)
            if expected - observed > threshold:
                signs.append(
                    ChannelingSign(
                        b.grind_clicks,
                        "ran_fast_when_finer",
                        f"at {a.grind_clicks:g} the shot ran faster than a finer "
                        f"grind should, by more than shots normally vary -- the "
                        f"water may be finding a channel",
                        a,
                    )
                )

    # 2. Reproducibility collapse: variance of ln(T_r) blowing up on the fine
    #    side. Needs a real spread of data before it can say anything.
    if len(measured) >= int(value_of("channeling_min_shots")):
        ratio_limit = value_of("channeling_variance_ratio")
        for pivot in measured:
            if pivot.grind_clicks is None:
                continue
            fine: list[float] = []
            coarse: list[float] = []
            for s in measured:
                tr = normalised_time(s)
                if s.grind_clicks is None or not tr:
                    continue
                bucket = (
                    fine
                    if not is_finer(pivot.grind_clicks, s.grind_clicks, caps)
                    else coarse
                )
                bucket.append(math.log(tr))
            if len(fine) >= 3 and len(coarse) >= 3:
                var_fine = statistics.pvariance(fine)
                var_coarse = statistics.pvariance(coarse)
                if var_coarse > 0 and var_fine / var_coarse > ratio_limit:
                    signs.append(
                        ChannelingSign(
                            pivot.grind_clicks,
                            "spread",
                            "shots at and below this setting vary far more than "
                            "the coarser ones, which is what channeling looks "
                            "like in the data",
                        )
                    )

    for s in measured:
        tr = normalised_time(s)
        if s.grind_clicks is None or tr is None:
            continue
        sour = s.taste_axis in ("sour", "very_sour")
        # 3. Long *and* sour: water spent a long time in the basket and still
        #    under-extracted, so it was not passing through the coffee.
        if sour and target is not None and tr > target.tr_hi:
            signs.append(
                ChannelingSign(
                    s.grind_clicks,
                    "long_and_sour",
                    f"{s.grind_clicks:g} produced a long shot that still "
                    f"tasted sour -- the water is channeling, so finer "
                    f"would make it worse",
                    s,
                )
            )
            continue
        # 4. Sour *and* drying: under- and over-extracted coffee in one cup,
        #    the signature of a bed extracted unevenly (Lee 2023).
        if sour and s.astringent:
            signs.append(
                ChannelingSign(
                    s.grind_clicks,
                    "sour_and_drying",
                    f"{s.grind_clicks:g} tasted sour and drying at once, which "
                    f"is part of the puck over-extracting while water rushes "
                    f"past the rest",
                    s,
                )
            )
    return signs


def _confirmed(signs: Sequence[ChannelingSign]) -> bool:
    """Whether the signs are independent enough to stop the grinder.

    Independent means different shots, or different kinds of sign: two
    comparisons both built on one freak shot are one piece of evidence.
    """
    shots = {id(s.shot) for s in signs if s.shot is not None}
    kinds = {s.kind for s in signs}
    evidence = max(len(shots) + (1 if "spread" in kinds else 0), len(kinds))
    return evidence >= value_of("channeling_confirming_signs")


@dataclass(frozen=True)
class FinenessLimit:
    """The finest setting the engine will recommend, and why.

    ``clicks``/``reason`` is the finest setting any sign or limit implies --
    what the fit chart draws and the warning names. ``hard_clicks`` is the
    part that actually stops the grinder: the leap limit, plus the channeling
    signs once two independent ones agree. A single sign only warns
    (docs/science.md#channeling-detection).

    ``hard_kind`` says which of the two stops it. They are different claims --
    "the water is channeling" versus "that far past anything that worked is a
    guess" -- and only the first may start the remedies for channeling.
    """

    clicks: float | None
    reason: str | None
    hard_clicks: float | None = None
    hard_reason: str | None = None
    hard_kind: Literal["channeling", "guess"] | None = None


def finest_useful_clicks(
    history: Sequence[ShotRecord],
    caps: GrinderCaps,
    target: Target | None = None,
    beta: float | None = None,
    gamma: float = 0.0,
) -> FinenessLimit:
    """Where to stop grinding finer.

    Extraction yield peaks and then *declines* at fine settings, because flow
    goes inhomogeneous (docs/science.md#cameron). Past that peak, "the shot
    ran long, grind finer" makes extraction worse and less repeatable.
    """
    measured = [
        s
        for s in history
        if s.grind_clicks is not None and normalised_time(s) is not None
    ]
    signs = channeling_signs(history, caps, target, beta, gamma)
    confirmed = _confirmed(signs)

    # A consistently pre-infused, rested puck saturates evenly before full
    # pressure arrives, which is the standard channeling mitigation. Where the
    # user does that every time, the channeling floor genuinely sits finer
    # than it would otherwise -- so give back a step rather than holding them
    # at a limit measured under worse conditions. Only the channeling signs
    # get it: pre-infusion does nothing to the evidence the leap limit is
    # about.
    relief = _preinfuses_consistently(measured)
    candidates: list[tuple[float, str, bool, Literal["channeling", "guess"]]] = []
    for sign in signs:
        clicks, reason = sign.clicks, sign.reason
        if relief:
            clicks = finer_by(clicks, value_of("preinfusion_channeling_relief"), caps)
            reason = (
                f"{reason}. Your pre-infusion is consistent, which lets the puck "
                f"take a slightly finer grind than it otherwise would"
            )
        candidates.append((clicks, reason, confirmed, "channeling"))

    # (The hardware end-stop is deliberately *not* a trigger here. It is a
    # different kind of limit and apply_guardrails applies it separately, so
    # that "your grinder won't go finer" is never mislabelled to the user as
    # "your shots are channeling".)

    # Never leap far below the finest setting that has actually worked. Not a
    # channeling sign but a limit on guessing, so it always holds -- and it is
    # labelled as what it is, for the same reason as the end-stop.
    acceptable = [
        s.grind_clicks
        for s in history
        if s.grind_clicks is not None and tasted_right(s)
    ]
    if acceptable:
        finest_good = min(acceptable) if caps.finer_sign < 0 else max(acceptable)
        candidates.append(
            (
                finer_by(finest_good, value_of("max_steps_finer_than_best"), caps),
                "more than a couple of steps finer than anything that has "
                "worked before is a guess, not a correction",
                True,
                "guess",
            )
        )

    def coarsest(
        pool: list[tuple[float, str, bool, Literal["channeling", "guess"]]],
    ) -> tuple[float, str, Literal["channeling", "guess"]] | None:
        if not pool:
            return None
        best = pool[0]
        for candidate in pool[1:]:
            if is_finer(best[0], candidate[0], caps):
                best = candidate
        return best[0], best[1], best[3]

    soft = coarsest(candidates)
    if soft is None:
        return FinenessLimit(None, None)
    hard = coarsest([c for c in candidates if c[2]])
    if hard is None:
        return FinenessLimit(soft[0], soft[1])
    return FinenessLimit(soft[0], soft[1], hard[0], hard[1], hard[2])


def _preinfuses_consistently(shots: Sequence[ShotRecord]) -> bool:
    """True when every recorded shot used a real and similar pre-infusion."""
    values = [s.preinfusion_s for s in shots if s.preinfusion_s is not None]
    if len(values) < 2 or len(values) < len(shots):
        return False
    if min(values) < value_of("preinfusion_min_for_relief_s"):
        return False
    return (max(values) - min(values)) <= value_of("prep_tolerance_s")


# --------------------------------------------------------------------------
# Recipe and guardrails
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Recipe:
    """What the engine recommends. Every number here is arithmetic, not prose."""

    dose_g: float
    grind_clicks: float | None = None
    yield_g: float | None = None
    brew_temp_c: float | None = None
    # The time to aim for, as a band: anything inside it is on target. The
    # grind is solved for its middle. Equal ends when the shot's own time is
    # the target (a fast shot that tasted right). docs/science.md#ratio-espresso.
    target_time_lo_s: float | None = None
    target_time_s: float | None = None
    # Suggested preparation. Echoes the user's own consistent routine until
    # there is enough variation to say whether changing it helps.
    preinfusion_s: float | None = None
    pause_s: float | None = None
    # True when those two only repeat the user's habit, rather than ask for a
    # different preparation.
    prep_is_usual: bool = False
    basis: Basis = "prior"
    confidence: float = 0.0
    guardrails_hit: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    # The note in `notes` that explains the grind number, and the setting it
    # is relative to (the last shot's). Kept so a guardrail that moves the
    # grind the other way can replace the note instead of contradicting it.
    grind_note: str | None = None
    anchor_clicks: float | None = None
    # Set when the recipe is not a plain correction of the last shot.
    step: Step | None = None

    def numeric_tokens(self) -> set[str]:
        """Every number this recipe legitimately contains.

        The rationale writer's output is checked against this set, so the LLM
        cannot introduce a number the engine did not produce.
        """
        tokens: set[str] = set()
        for value in (
            self.dose_g,
            self.grind_clicks,
            self.yield_g,
            self.brew_temp_c,
            self.target_time_lo_s,
            self.target_time_s,
            self.preinfusion_s,
            self.pause_s,
        ):
            if value is None:
                continue
            tokens.add(f"{value:g}")
            tokens.add(f"{value:.1f}")
            tokens.add(f"{round(value)}")
        return tokens


def tasted_right(shot: ShotRecord) -> bool:
    """Whether the user said this shot tasted right.

    Balanced on the taste axis, or rated 4+ with no taste given, and never
    drying: astringency is the over-extraction marker even in a cup someone
    rated well (docs/science.md#taste-mapping).
    """
    if shot.astringent:
        return False
    if shot.taste_axis is not None:
        return shot.taste_axis == "balanced"
    return shot.rating is not None and shot.rating >= 4


def face_value(shot: ShotRecord) -> TasteReading:
    """One shot's taste as if it were certain, for callers without a history."""
    offset = taste_offset(shot.taste_axis) or 0
    if offset < 0:
        return TasteReading("off", side=-1, tastings=1, agreeing=1)
    if offset > 0 or shot.astringent:
        return TasteReading(
            "off", side=1, drying=bool(shot.astringent), tastings=1, agreeing=1
        )
    if tasted_right(shot):
        return TasteReading("confirmed", tastings=1)
    return TasteReading("untasted")


def _times(count: int) -> str:
    """How often a taste came back, for a note; nothing for a single cup."""
    if count <= 1:
        return ""
    return " twice at this recipe" if count == 2 else f" {count} times at this recipe"


def fresh_note(days_since_roast: int | None) -> str | None:
    """The moving-target warning for coffee still degassing, or None.

    Said on every recipe for a coffee under the rest window, first shot
    included (docs/science.md#fresh-band).
    """
    if days_since_roast is None or days_since_roast >= value_of("degas_rest_days"):
        return None
    return (
        f"this coffee is {days_since_roast} days off roast; it is still "
        f"releasing CO2, so flow will be erratic and the target will move "
        f"until about day {value_of('degas_rest_days'):.0f}"
    )


def correct(
    last: ShotRecord,
    target: Target,
    beta: float | None,
    grinder: GrinderCaps,
    machine: MachineCaps,
    days_since_roast: int | None = None,
    roast_level_ord: int | None = None,
    dose_g: float | None = None,
    gamma: float = 0.0,
    noise_ln: float | None = None,
    replicates: Sequence[ShotRecord] = (),
    taste: TasteReading | None = None,
) -> Recipe:
    """Propose the next recipe from the last measured shot.

    One lever at a time, in priority order: the first rule that fires decides
    the change, and the rest are recorded as what to try next. Changing two
    things at once means learning nothing from the result.

    ``dose_g`` is the dose the user asked for. Left out, the next shot keeps
    the anchor's dose -- the dose they actually use for this coffee.

    ``gamma`` is the law's dose exponent (docs/science.md#dose-term). The
    anchor's time is carried to the new dose with it before anything is
    compared, so a dose change moves the grind by exactly what it is expected
    to do to the shot. Zero switches the dose term off.

    ``replicates`` are this coffee's other shots. Those at the last shot's
    setting and dose, prepared the same way, are averaged with it, and a new
    setting is only named when the gap to the target is bigger than the
    per-shot scatter ``noise_ln`` allows for that many shots -- otherwise the
    advice is to pull it again (docs/science.md#deadband).

    ``taste`` is what this recipe's tastings add up to
    (docs/science.md#taste-noise). Left out, the last shot is taken at its word.
    """
    if taste is None:
        taste = face_value(last)
    repeatable = taste.verdict in ("confirmed", "promising", "unclear")
    notes: list[str] = []
    dose = last.dose_g if dose_g is None else dose_g
    dose_changed = abs(dose - last.dose_g) >= value_of("dose_pair_min_diff_g")
    if dose_changed and not gamma:
        # No dose term, so the setting below is still solved
        # for the anchor's dose. Say so rather than let the time move without
        # warning.
        notes.append(
            "you changed the dose from your last shot on this coffee, and the "
            "grind is still worked out from that shot -- a heavier dose runs "
            "slower and a lighter one faster, so watch the time"
        )
    ratio = brew_ratio(last)
    pool = [last] + [
        s
        for s in replicates
        if s is not last
        and s.grind_clicks == last.grind_clicks
        and abs(s.dose_g - last.dose_g) < value_of("dose_pair_min_diff_g")
        and prep_comparable(last, s)
        and normalised_time(s)
    ]
    logs: list[float] = []
    for s in pool:
        tr_s = normalised_time(s)
        if tr_s:
            # What each shot would have run at the new dose.
            carried = gamma * math.log(dose / s.dose_g) if gamma and s.dose_g else 0.0
            logs.append(math.log(tr_s) + carried)
    tr = math.exp(statistics.fmean(logs)) if logs else None
    grind = last.grind_clicks
    temp_lo, temp_hi = temp_band_for_roast(roast_level_ord)
    temp = (
        min(max(last.brew_temp_c or (temp_lo + temp_hi) / 2, temp_lo), temp_hi)
        if machine.temp_controllable
        else None
    )
    if temp is not None and last.brew_temp_c is not None and repeatable:
        # "Keep it the same" includes the temperature: the roast's band is a
        # starting point, not a reason to move a recipe that is being repeated.
        temp = last.brew_temp_c

    fresh_warning = fresh_note(days_since_roast)
    fresh = fresh_warning is not None
    if fresh_warning:
        notes.append(fresh_warning)

    def build(**overrides: object) -> Recipe:
        base: dict[str, object] = {
            "dose_g": dose,
            "grind_clicks": grind,
            "yield_g": round(target.ratio_aim * dose, 1),
            "brew_temp_c": temp,
            "target_time_lo_s": target.time_lo,
            "target_time_s": target.time_hi,
            "notes": tuple(notes),
            "anchor_clicks": last.grind_clicks,
        }
        base.update(overrides)
        return Recipe(**base)  # type: ignore[arg-type]

    def repeat(**overrides: object) -> Recipe:
        """The same shot again: its own ratio, not the textbook one."""
        meant = recipe_ratio(last)
        if meant is not None:
            overrides.setdefault("yield_g", round(meant * dose, 1))
        return build(grind_note=notes[-1], **overrides)

    # 1. Ratio first: it is measured, not inferred, and T_r normalises it out
    #    of the time comparison anyway.
    if ratio is not None and not ratio_in_band(ratio, target):
        notes.append(
            f"your ratio was 1:{ratio:.1f}; aiming for 1:{target.ratio_aim:g} "
            f"first, since that is the number you measured directly"
        )
        return build()

    # 2. Time out of band -> grind is the lever.
    if beta is not None and tr is not None:
        tr_lo, tr_hi = target.tr_lo, target.tr_hi
        if fresh:
            widen = value_of("fresh_band_widening")
            centre = (tr_lo + tr_hi) / 2
            tr_lo = centre - (centre - tr_lo) * widen
            tr_hi = centre + (tr_hi - centre) * widen
        if (
            grind is not None
            and not (tr_lo <= tr <= tr_hi)
            and not dose_changed
            and taste.verdict in ("confirmed", "promising")
        ):
            # The time band is a taste convention, not a physical optimum: a
            # fast shot that tastes balanced is a valid operating point, and
            # chasing the clock drives every coffee finer into the clogged
            # regime (docs/science.md#ratio-espresso). Keep what worked.
            notes.append(
                f"your shot ran {'long' if tr > tr_hi else 'fast'} for the usual "
                f"range but this recipe tasted right, and the cup is the target, not the "
                f"clock -- keep the setting and repeat it"
            )
            own = round(last.time_s) if last.time_s is not None else None
            return repeat(
                target_time_lo_s=own if own is not None else target.time_lo,
                target_time_s=own if own is not None else target.time_hi,
            )
        if (
            grind is not None
            and not (tr_lo <= tr <= tr_hi)
            and noise_ln is not None
            # How far outside the band, measured to the nearer edge: the
            # question is whether the shot is really out of it at all.
            and abs(math.log(tr / (tr_hi if tr > tr_hi else tr_lo)))
            <= noise_ln / math.sqrt(len(logs))
        ):
            # Inside what one shot can resolve: a new click number here would
            # be fitting noise. Another shot at this setting narrows it.
            notes.append(
                f"your shot ran {'long' if tr > tr_hi else 'fast'}, but by less "
                f"than shots at one setting normally vary -- pull the same shot "
                f"again before changing the grind"
            )
            return repeat()
        if grind is not None and not (tr_lo <= tr <= tr_hi):
            tr_aim = (tr_lo + tr_hi) / 2
            proposed = solve_grind(grind, tr, tr_aim, beta)
            move = proposed - grind
            cap = value_of("max_move_fraction") * abs(1.0 / beta)
            if abs(move) > cap:
                move = math.copysign(cap, move)
                notes.append(
                    "moving in a smaller step than the maths suggests, because "
                    "a big jump teaches you nothing about which way to go next"
                )
            if fresh:
                move *= value_of("fresh_correction_damping")
            direction = "finer" if is_finer(grind + move, grind, grinder) else "coarser"
            if dose_changed and gamma:
                notes.append(
                    f"at {dose:g} g instead of {last.dose_g:g} g your last shot "
                    f"would run {'long' if tr > tr_hi else 'fast'} for the "
                    f"ratio, so go {direction} to keep the time"
                )
            else:
                notes.append(
                    f"your shot ran {'long' if tr > tr_hi else 'fast'} for the "
                    f"ratio, so go {direction}"
                )
            return build(
                grind_clicks=snap_to_step(grind + move, grinder),
                grind_note=notes[-1],
            )
        if dose_changed and gamma:
            notes.append(
                f"at {dose:g} g your last shot's setting should still land in "
                f"the time range, so the grind stays"
            )

    # 3. Time is fine but it does not taste right. Ratio and grind first,
    #    temperature last: on its own, brew temperature barely moves what is
    #    extracted (docs/science.md#temp-by-roast).
    if taste.verdict == "off":
        times = _times(taste.agreeing)
        if taste.side < 0:  # sour: under-extracted
            longer = longer_ratio(target)
            if ratio is None or ratio < longer - value_of("recipe_ratio_tolerance"):
                notes.append(
                    f"tasted sour{times} with the timing on target, so let it run a "
                    f"little longer rather than changing the grind"
                )
                return build(yield_g=round(longer * dose, 1))
            if machine.temp_controllable and temp is not None and temp < temp_hi:
                notes.append(
                    "still sour at the long end of the ratio range, so extract a "
                    "little harder: up 1 C"
                )
                return build(brew_temp_c=min(temp + 1.0, temp_hi))
            if grind is not None:
                notes.append(
                    "still sour at the long end of the ratio range: one step finer"
                )
                return build(
                    grind_clicks=snap_to_step(finer_by(grind, 1, grinder), grinder),
                    grind_note=notes[-1],
                )
            notes.append(
                "still sour, and no lever is left that this recipe can move -- "
                "check the puck preparation and the coffee's freshness"
            )
            return build()
        # bitter
        if not taste.drying:
            # Bitter without astringency is usually roast character, not
            # over-extraction. Moving the grind here is the most common false
            # correction in dial-in advice. See docs/science.md#taste-mapping.
            shorter = shorter_ratio(target)
            notes.append(
                f"bitter{times} but not drying, which usually means roast character "
                "rather than over-extraction -- shortening the shot instead of "
                "touching the grind"
            )
            return build(yield_g=round(shorter * dose, 1))
        if grind is not None:
            notes.append(
                f"drying{times} with the timing in band: over-extracted, so one "
                f"step coarser"
            )
            return build(
                grind_clicks=snap_to_step(finer_by(grind, -1, grinder), grinder),
                grind_note=notes[-1],
            )
        shorter = shorter_ratio(target)
        if ratio is None or ratio > shorter + 0.05:
            notes.append("drying and bitter: over-extracted, so stop it a bit sooner")
            return build(yield_g=round(shorter * dose, 1))
        if machine.temp_controllable and temp is not None and temp > temp_lo:
            notes.append("drying and bitter: over-extracted, so down 1 C")
            return build(brew_temp_c=max(temp - 1.0, temp_lo))
        notes.append(
            "drying and bitter, and no lever is left that this recipe can move "
            "-- check the puck preparation"
        )
        return build()

    # Nothing above moved a number, so the next shot is the same one again.
    if taste.verdict == "untasted":
        if last.rating is not None and last.rating <= 2:
            notes.append(
                "rated low, but without a taste there is no telling which way "
                "to go -- mark it sour or bitter next time"
            )
        else:
            notes.append(
                "no taste given -- if it tasted good, repeat it; if not, mark "
                "how it tasted so the next step has a direction"
            )
    elif taste.verdict == "promising":
        notes.append("this one is promising -- repeat it once more before trusting it")
    elif taste.verdict == "unclear":
        notes.append(
            "the taste is not clear enough yet to change anything -- pull the "
            "same shot again, since "
            + (
                "a single cup can mislead"
                if taste.tastings <= 1
                else "the cups so far disagree"
            )
        )
    elif taste.verdict == "scattered":
        notes.append(
            "this recipe has tasted sour and bitter in turn, so another setting "
            "will not settle it -- look at the puck preparation first, and "
            "repeat the same recipe"
        )
    else:
        notes.append("this one looks on target -- keep it the same and repeat it")
    return repeat()


def resistance_disagreement(
    shot: ShotRecord, reference: Sequence[ShotRecord]
) -> str | None:
    """Check the pull time against the time it took pressure to build.

    Time from pump-on to the gauge first moving is a second, independent
    reading of how hard the puck is to push water through -- taken before the
    shot even runs. Grind moves both readings together: a finer puck is slower
    to pressurise *and* slower to pull.

    When they disagree -- normal time-to-pressure but a long pull, or the
    reverse -- the bed's resistance changed after it was wetted, which points
    at distribution, puck prep or channeling rather than at the grinder. Returns a
    plain-language note, or None when the two agree or there is nothing to
    compare against.
    """
    if shot.preinfusion_s is None or shot.preinfusion_s <= 0:
        return None
    tr = normalised_time(shot)
    if tr is None:
        return None

    peers = [
        s
        for s in reference
        if s is not shot
        and s.preinfusion_s is not None
        and s.preinfusion_s > 0
        and normalised_time(s) is not None
        and s.grind_clicks == shot.grind_clicks
    ]
    if not peers:
        return None

    baseline_pi = statistics.median(
        [s.preinfusion_s for s in peers if s.preinfusion_s is not None]
    )
    baseline_tr = statistics.median(
        [t for t in (normalised_time(s) for s in peers) if t is not None]
    )
    if baseline_pi <= 0 or baseline_tr <= 0:
        return None

    pressure_ratio = shot.preinfusion_s / baseline_pi
    pull_ratio = tr / baseline_tr
    threshold = value_of("resistance_disagreement_ratio")

    # Grind moves both readings together, so it is the *gap* between them that
    # carries information -- not either one on its own.
    if pull_ratio > threshold * pressure_ratio:
        return (
            "the puck took the usual time to come up to pressure but then "
            "pulled slowly, so the resistance appeared after it was wetted -- "
            "that points at distribution or puck prep rather than the grind"
        )
    if pressure_ratio > threshold * pull_ratio:
        return (
            "pressure took much longer to build than usual but the shot then "
            "ran normally, which usually means the puck was denser at the top "
            "than through its depth"
        )
    return None


@dataclass(frozen=True)
class DoseReduction:
    """Cameron et al.'s move, offered alongside the recipe rather than in it.

    Less coffee, a coarser grind, the same drink (docs/science.md#dose-reduction).
    It is deliberately *not* folded into the recipe: the shot it describes
    runs faster and at a longer ratio than the engine's bands aim for, because
    the point is better extraction, not the clock, and the guardrails would
    otherwise undo it. Every number is still the engine's.
    """

    dose_g: float
    yield_g: float | None
    grind_clicks: float | None
    channeled_shots: int
    note: str


def channeled_shots(
    shots: Sequence[ShotRecord],
    caps: GrinderCaps,
    target: Target | None,
    beta: float | None = None,
    gamma: float = 0.0,
) -> list[ShotRecord]:
    """The shots that show a channeling sign, by the floor's own triggers.

    The per-shot signs of channeling_signs(): a finer shot that ran faster
    than the law allows, a long shot that still tasted sour, and a shot that
    was sour and drying at once.
    """
    flagged: list[ShotRecord] = []
    for sign in channeling_signs(shots, caps, target, beta, gamma):
        if sign.shot is not None and all(sign.shot is not f for f in flagged):
            flagged.append(sign.shot)
    return flagged


def dose_reduction(
    bean_history: Sequence[ShotRecord],
    recipe: Recipe,
    caps: GrinderCaps,
    machine: MachineCaps,
    target: Target | None,
    beta: float | None = None,
) -> DoseReduction | None:
    """Suggest using less coffee when channeling keeps coming back at this dose.

    Only once the channeling floor has taken the grind lever away -- before
    that, grinding is still the simpler fix -- and only when this coffee has
    channeled repeatedly at the dose the recipe is for. Not offered again once
    a markedly lighter dose has been tried on this coffee: from then on its
    shots are the evidence, and the dose term lets the law learn from them.
    """
    if not bean_history:
        return None
    if "grind_channeling_floor" not in recipe.guardrails_hit:
        return None

    dose = recipe.dose_g
    fraction = value_of("cameron_dose_reduction")
    if any(s.dose_g <= dose * (1.0 - fraction / 2.0) for s in bean_history):
        return None

    tolerance = value_of("dose_pair_min_diff_g")
    at_dose = [s for s in bean_history if abs(s.dose_g - dose) < tolerance]
    flagged = channeled_shots(at_dose, caps, target, beta)
    if len(flagged) < value_of("cameron_min_channeled_shots"):
        return None

    floor = (
        machine.basket_size_g * value_of("basket_fill_lo")
        if machine.basket_size_g is not None
        else value_of("dose_min_g")
    )
    lighter = max(round(dose * (1.0 - fraction) * 2.0) / 2.0, math.ceil(floor * 2) / 2)
    if lighter > dose - tolerance:
        # The basket cannot take a meaningfully smaller dose.
        return None

    grind = recipe.grind_clicks
    if grind is not None:
        grind = snap_to_step(finer_by(grind, -1.0, caps), caps)
        if caps.min_clicks is not None:
            grind = max(grind, caps.min_clicks)
        if caps.max_clicks is not None:
            grind = min(grind, caps.max_clicks)

    drink = recipe.yield_g
    parts = [
        f"channeling has come back in {len(flagged)} of your shots of this coffee "
        f"at {dose:g} g, and the grind cannot go any finer",
        f"the fix measured by Cameron et al. is less coffee and a coarser grind: "
        f"try {lighter:g} g",
    ]
    if drink is not None:
        parts[-1] += f", still to about {drink:g} g out"
    if grind is not None:
        parts[-1] += f", at {grind:g}"
    parts.append(
        "expect a faster, longer-ratio shot, and judge it by taste rather than "
        "the clock"
    )
    return DoseReduction(
        dose_g=lighter,
        yield_g=drink,
        grind_clicks=grind,
        channeled_shots=len(flagged),
        note="; ".join(parts),
    )


@dataclass(frozen=True)
class PrepExperiment:
    """A deliberate one-shot change to pre-infusion, with the grind held.

    The grind is held on the same principle `correct()` already follows: one
    lever at a time, because changing two things teaches nothing about either.
    Holding it means *not overriding* the number the guardrails settled on:
    this experiment only ever runs because the channeling floor clamped the
    grind, so re-pointing it at the last shot's setting could put it finer
    than the floor and quietly undo that clamp.
    """

    preinfusion_s: float
    pause_s: float | None
    note: str


def preinfusion_experiment(
    shots: Sequence[ShotRecord],
    grind_is_stuck: bool,
) -> PrepExperiment | None:
    """Propose a longer pre-infusion when the grind has nothing left to give.

    There is a dead end this resolves. Once the channeling floor binds, the
    engine may not grind finer, so a shot that is still too fast has no lever
    left -- and `prep_advice` would go on reporting back the user's own usual
    duration while its note told them to try a longer one. Advice and number
    contradicted each other, and nothing ever changed.

    Pre-infusion is the right lever precisely there: saturating the bed before
    full pressure is the standard mitigation for the channeling the floor is
    reacting to, and it is the one variable in this user's history that has
    never been varied. The target is not arbitrary -- it is
    `preinfusion_min_for_relief_s`, the duration at which this engine already
    credits pre-infusion with letting a puck take a finer grind, so a
    successful experiment also unlocks that step.

    Returns None when the experiment does not apply or has already gathered
    enough shots, after which `prep_advice` compares the two durations.
    """
    if not grind_is_stuck:
        return None

    recorded = [s for s in shots if s.preinfusion_s is not None and s.preinfusion_s > 0]
    if len(recorded) < value_of("min_shots_for_prep_advice"):
        return None

    durations = [s.preinfusion_s for s in recorded if s.preinfusion_s is not None]
    tolerance = value_of("prep_tolerance_s")
    floor = min(durations)
    # The baseline is the habitual duration, not the overall median: once the
    # experiment is running the long shots would drag a plain median upward
    # and the target would creep away from where it started.
    baseline = statistics.median([d for d in durations if d <= floor + tolerance])

    relief_threshold = value_of("preinfusion_min_for_relief_s")
    if baseline >= relief_threshold:
        # Already pre-infusing long enough to count as mitigation. Nothing to
        # test, and the channeling floor is not going to move on this lever.
        return None

    target = max(baseline + value_of("preinfusion_experiment_step_s"), relief_threshold)
    target = round(target * 2) / 2

    gathered = sum(1 for d in durations if d >= target - 0.5)
    if gathered >= value_of("min_shots_at_new_prep"):
        # Enough shots at the new duration; prep_advice can compare them now.
        return None

    pause = _median_s([s.pause_s for s in recorded if s.pause_s is not None] or [0.0])
    note = (
        f"Leave the grind exactly as given here and pre-infuse for about "
        f"{target:g} s instead of your usual {baseline:g} s. A finer grind is "
        f"not available -- the floor is already holding it there -- and "
        f"pre-infusion is the one thing you have never varied, so it is the "
        f"only lever left that can still tell us something. Wetting the bed "
        f"gently before full pressure is what stops water carving a channel "
        f"through it. Change nothing else, or the result will not be readable."
    )
    return PrepExperiment(
        preinfusion_s=target,
        pause_s=pause if pause > 0 else None,
        note=note,
    )


def _median_s(durations: Sequence[float]) -> float:
    """To the tenth, as the timer measures: the middle of 2.8 and 2.9 is
    2.8499999999999996 in floating point, and that is shown as it is."""
    return round(statistics.median(durations), 1)


class PrepAdvice(NamedTuple):
    """Pre-infusion and rest, and whether they only repeat the user's habit."""

    preinfusion_s: float | None
    pause_s: float | None
    note: str
    is_usual: bool = True


def prep_advice(
    shots: Sequence[ShotRecord],
) -> PrepAdvice:
    """Suggest pre-infusion and pause durations, or explain why it can't yet.

    Gated on data like every other learned quantity. Below the threshold this
    reports back the user's own most consistent routine, which is genuinely
    useful -- keeping preparation identical is what makes the grind evidence
    readable -- without pretending to know an optimum it has not measured.
    """
    recorded = [s for s in shots if s.preinfusion_s is not None and s.preinfusion_s > 0]
    if not recorded:
        return PrepAdvice(
            None,
            None,
            (
                "Pre-infusion is not recorded yet. Timing it is what stops a "
                "preparation difference being mistaken for a grind difference."
            ),
        )

    pi = _median_s([s.preinfusion_s for s in recorded if s.preinfusion_s])
    pauses = [s.pause_s for s in recorded if s.pause_s is not None]
    pause = _median_s(pauses) if pauses else None

    if len(recorded) < value_of("min_shots_for_prep_advice"):
        return PrepAdvice(
            pi,
            pause,
            (
                f"Keeping pre-infusion at about your usual {pi:g} s keeps these "
                f"shots comparable. Once there are more of them, and at more than "
                f"one duration, the engine can start telling you whether changing "
                f"it actually helps."
            ),
        )

    distinct = {round(s.preinfusion_s) for s in recorded if s.preinfusion_s}
    if len(distinct) < 2:
        return PrepAdvice(
            pi,
            pause,
            (
                f"You have always pre-infused for about {pi:g} s, so there is "
                f"nothing to compare it against. Trying a longer one on a few "
                f"shots would tell us whether it helps this coffee."
            ),
        )

    # Two durations at least: compare them, but only on enough rated shots at
    # each -- one well-rated shot is a single puck, not a finding.
    groups: dict[int, list[ShotRecord]] = {}
    for shot in recorded:
        if shot.preinfusion_s:
            groups.setdefault(round(shot.preinfusion_s), []).append(shot)
    # The habit: the duration pulled most, the shorter on a tie.
    habit = max(groups, key=lambda d: (len(groups[d]), -d))
    needed = int(value_of("min_shots_at_new_prep"))

    def rated(duration: int) -> list[int]:
        return [s.rating for s in groups[duration] if s.rating is not None]

    def routine(duration: int) -> tuple[float, float | None]:
        shots = groups[duration]
        durations = [s.preinfusion_s for s in shots if s.preinfusion_s]
        rests = [s.pause_s for s in shots if s.pause_s is not None]
        return (
            _median_s(durations),
            _median_s(rests) if rests else None,
        )

    habit_pi, habit_pause = routine(habit)
    comparable = [d for d in groups if len(rated(d)) >= needed]
    if habit not in comparable or len(comparable) < 2:
        return PrepAdvice(
            habit_pi,
            habit_pause,
            (
                f"Keeping pre-infusion at your usual {habit_pi:g} s. There are "
                f"not yet {needed} rated shots at each of two durations, so "
                f"whether another one is better is still unmeasured."
            ),
        )

    best = max(comparable, key=lambda d: (statistics.median(rated(d)), d == habit))
    best_pi, best_pause = routine(best)
    if best == habit:
        return PrepAdvice(
            habit_pi,
            habit_pause,
            (
                f"Your shots at your usual {habit_pi:g} s rate at least as well "
                f"as at the other durations you have tried, so keep it."
            ),
        )
    return PrepAdvice(
        best_pi,
        best_pause,
        (
            f"Your shots pre-infused for about {best_pi:g} s rate better than "
            f"at your usual {habit_pi:g} s, over at least {needed} rated shots "
            f"each" + (f", with a {best_pause:g} s rest" if best_pause else "") + "."
        ),
        is_usual=False,
    )


def temp_band_for_roast(roast_level_ord: int | None) -> tuple[float, float]:
    """Brew temperature window by roast level. docs/science.md#temp-by-roast."""
    if roast_level_ord is not None and roast_level_ord <= 2:
        return value_of("temp_light_lo"), value_of("temp_light_hi")
    if roast_level_ord is not None and roast_level_ord >= 4:
        return value_of("temp_dark_lo"), value_of("temp_dark_hi")
    return value_of("temp_medium_lo"), value_of("temp_medium_hi")


def _direction(clicks: float, anchor: float, caps: GrinderCaps) -> str:
    if is_finer(clicks, anchor, caps):
        return "finer"
    if is_finer(anchor, clicks, caps):
        return "coarser"
    return "same"


def _rewrite_grind_note(
    notes: list[str],
    recipe: Recipe,
    given: float,
    proposed: float,
    held_by: str,
    caps: GrinderCaps,
) -> tuple[list[str], str | None]:
    """Replace the correction's grind note when a guardrail turned it around.

    The correction says which way to go from the last shot ("go finer");
    a guardrail that then holds the grind at or past the last shot's setting
    makes that sentence false beside the number actually given. Only the
    direction is checked: a clamp that still lands finer, just less so,
    leaves "go finer" true. Returns the notes and the grind note to keep.
    """
    anchor = recipe.anchor_clicks
    if recipe.grind_note is None or anchor is None or recipe.grind_note not in notes:
        return notes, recipe.grind_note
    wanted = _direction(proposed, anchor, caps)
    given_way = _direction(given, anchor, caps)
    if wanted == given_way:
        return notes, recipe.grind_note
    wanted_words = (
        "keep the setting" if wanted == "same" else f"go {wanted} than {anchor:g}"
    )
    if given_way == "same":
        replacement = (
            f"keep the grind at {anchor:g}: the last shot on its own would "
            f"{wanted_words}, but {held_by}"
        )
    else:
        replacement = (
            f"go {given_way}, to {given:g}: the last shot on its own would "
            f"{wanted_words}, but {held_by}"
        )
    notes = [replacement if note == recipe.grind_note else note for note in notes]
    return notes, replacement


def apply_guardrails(
    recipe: Recipe,
    grinder: GrinderCaps,
    machine: MachineCaps,
    history: Sequence[ShotRecord] = (),
    target: Target | None = None,
    beta: float | None = None,
    gamma: float = 0.0,
) -> Recipe:
    """Clamp every field to what the hardware and the user's history allow.

    Runs on numbers, before any language model sees them. Every clamp is
    recorded in guardrails_hit so the UI can show it rather than silently
    changing what the user asked for.
    """
    hits = list(recipe.guardrails_hit)
    notes = list(recipe.notes)
    grind_note = recipe.grind_note
    grind = recipe.grind_clicks
    dose = recipe.dose_g
    temp = recipe.brew_temp_c
    yield_g = recipe.yield_g

    # --- grind ---------------------------------------------------------
    if grind is not None:
        # What last moved the grind away from the correction's number, in
        # words for the note that replaces the correction's own.
        held_by: str | None = None
        limit = finest_useful_clicks(history, grinder, target, beta, gamma)
        if limit.hard_clicks is not None and is_finer(
            grind, limit.hard_clicks, grinder
        ):
            grind = limit.hard_clicks
            if limit.hard_kind == "channeling":
                hits.append("grind_channeling_floor")
                held_by = "the channeling floor holds it there"
            else:
                hits.append("grind_finer_than_best")
                held_by = "that is as far past your best shots as is safe to guess"
            if limit.hard_reason:
                notes.append(limit.hard_reason)
        elif limit.clicks is not None and is_finer(grind, limit.clicks, grinder):
            # One sign is not enough to take the grinder away -- a single shot
            # carries several clicks of noise. Say what was seen and let the
            # shot run (docs/science.md#channeling-detection).
            hits.append("grind_channeling_warning")
            if limit.reason:
                notes.append(
                    f"a possible sign of channeling: {limit.reason}. Worth "
                    f"watching, but one sign is not enough to stop going finer"
                )

        if grinder.min_clicks is not None and grind < grinder.min_clicks:
            grind = grinder.min_clicks
            hits.append("grind_hardware_min")
            held_by = "your grinder's range ends there"
        if grinder.max_clicks is not None and grind > grinder.max_clicks:
            grind = grinder.max_clicks
            hits.append("grind_hardware_max")
            held_by = "your grinder's range ends there"

        snapped = snap_to_step(grind, grinder)
        if snapped != grind:
            hits.append("grind_snapped_to_step")
            grind = snapped

        if held_by is not None and recipe.grind_clicks is not None:
            notes, grind_note = _rewrite_grind_note(
                notes, recipe, grind, recipe.grind_clicks, held_by, grinder
            )

    # --- dose ----------------------------------------------------------
    asked_dose = dose
    if machine.basket_size_g is not None:
        lo = machine.basket_size_g * value_of("basket_fill_lo")
        hi = machine.basket_size_g * value_of("basket_fill_hi")
        if dose < lo or dose > hi:
            dose = min(max(dose, lo), hi)
            hits.append("dose_basket_capacity")
            notes.append(f"your basket holds about {machine.basket_size_g:g} g")
    else:
        # Without a recorded basket: the range of espresso baskets.
        lo, hi = value_of("dose_min_g"), value_of("dose_max_g")
        if dose < lo or dose > hi:
            dose = min(max(dose, lo), hi)
            hits.append("dose_plausible_range")
    if dose != asked_dose and asked_dose > 0:
        # Keep the ratio: the output was sized for the dose that was asked for.
        scale = dose / asked_dose
        if yield_g is not None:
            yield_g = round(yield_g * scale, 1)

    # --- ratio / yield -------------------------------------------------
    if target is not None and yield_g is not None and dose > 0:
        ratio = yield_g / dose
        if not ratio_in_band(ratio, target):
            ratio = min(max(ratio, target.ratio_lo), target.ratio_hi)
            yield_g = round(ratio * dose, 1)
            hits.append("ratio_out_of_band")
    if yield_g is not None and yield_g <= dose:
        # Not a preference: a beverage lighter than the dry coffee is a
        # logging error, not a recipe.
        yield_g = None
        hits.append("yield_below_dose_rejected")

    # --- temperature ---------------------------------------------------
    if temp is not None and not machine.temp_controllable:
        # Telling someone with a fixed-temperature machine to change the
        # temperature is noise.
        temp = None
        hits.append("temp_not_controllable")
    elif temp is not None:
        lo = machine.temp_min_c if machine.temp_min_c is not None else temp
        hi = machine.temp_max_c if machine.temp_max_c is not None else temp
        clamped = min(max(temp, lo), hi)
        if clamped != temp:
            temp = clamped
            hits.append("temp_machine_range")

    return replace(
        recipe,
        dose_g=round(dose, 1),
        grind_clicks=grind,
        yield_g=yield_g,
        brew_temp_c=temp,
        guardrails_hit=tuple(hits),
        notes=tuple(notes),
        grind_note=grind_note,
    )
