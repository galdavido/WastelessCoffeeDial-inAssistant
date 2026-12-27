"""A taster with off moments, dialling in a coffee. TEST FIXTURE ONLY.

The coffee has one best grind. Every cup's true taste and quality follow from
how far the recipe is from it; what the taster reports is that plus noise of
width ``sigma``. ``run()`` lets the engine advise shot after shot and counts
how often it leaves a good recipe for a worse one.

It uses only what engine 1.3.0 also had, so one file scores both versions:
``PYTHONPATH=<their src>:tests python tests/_taste_sim.py``.
"""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Iterable
from dataclasses import dataclass

from _fixtures import K6, MACHINE_18G
from core.brewing import ShotRecord, TasteAxis, beta_prior, target_for
from core.calibration import fit_setup
from core.next_step import corrected_recipe

TARGET = target_for()
AXES: dict[int, TasteAxis] = {
    -2: "very_sour",
    -1: "sour",
    0: "balanced",
    1: "bitter",
    2: "very_bitter",
}
TIME_NOISE_LN = 0.12


@dataclass(frozen=True)
class SimResult:
    """Means over all simulated coffees."""

    wrong_moves: float  # per coffee: left a good recipe for a truly worse one
    shots_to_good: float  # first cup whose true taste is balanced
    mean_quality: float  # true quality, 1-5, over every cup
    final_quality: float  # the same over the last five


def true_taste(clicks: float, ratio: float, optimum: float) -> float:
    """Finer and longer both extract more, toward bitter."""
    return 0.35 * (optimum - clicks) + 1.5 * (ratio - 2.0)


def true_quality(clicks: float, ratio: float, optimum: float) -> float:
    return max(1.0, 5.0 - 1.2 * abs(true_taste(clicks, ratio, optimum)))


def _clip(value: float, lo: int, hi: int) -> int:
    return max(lo, min(hi, round(value)))


def _one_coffee(sigma: float, seed: int, shots: int) -> tuple[int, int, list[float]]:
    rng = random.Random(seed)
    optimum = float(rng.randint(28, 38))
    clicks = optimum + rng.choice((-4.0, 4.0))
    dose, yield_g = 18.0, 36.0
    beta = beta_prior(K6)
    history: list[ShotRecord] = []
    qualities: list[float] = []
    wrong, first_good = 0, shots
    for n in range(shots):
        ratio = yield_g / dose
        taste = true_taste(clicks, ratio, optimum)
        quality = true_quality(clicks, ratio, optimum)
        qualities.append(quality)
        if abs(taste) < 0.5 and first_good == shots:
            first_good = n
        ln_tr = math.log(27.5 / 2.0) + beta * (clicks - 33.0)
        time_s = ratio * math.exp(ln_tr + rng.gauss(0.0, TIME_NOISE_LN))
        history.insert(
            0,
            ShotRecord(
                dose,
                bean_id=1,
                grind_clicks=clicks,
                yield_g=yield_g,
                time_s=time_s,
                taste_axis=AXES[_clip(taste + rng.gauss(0.0, sigma), -2, 2)],
                rating=_clip(quality + rng.gauss(0.0, sigma), 1, 5),
            ),
        )
        fit = fit_setup(history, K6, beta, bean_id=1)
        recipe = corrected_recipe(history, TARGET, K6, MACHINE_18G, fit)
        assert recipe.grind_clicks is not None and recipe.yield_g is not None
        moved = (recipe.grind_clicks, recipe.yield_g) != (clicks, yield_g)
        clicks, yield_g, dose = recipe.grind_clicks, recipe.yield_g, recipe.dose_g
        after = true_quality(clicks, yield_g / dose, optimum)
        if moved and abs(taste) < 0.5 and after < quality - 1e-9:
            wrong += 1
    return wrong, first_good, qualities


def run(sigma: float, seeds: Iterable[int], shots: int = 20) -> SimResult:
    coffees = [_one_coffee(sigma, seed, shots) for seed in seeds]
    return SimResult(
        wrong_moves=statistics.fmean(c[0] for c in coffees),
        shots_to_good=statistics.fmean(c[1] for c in coffees),
        mean_quality=statistics.fmean(statistics.fmean(c[2]) for c in coffees),
        final_quality=statistics.fmean(statistics.fmean(c[2][-5:]) for c in coffees),
    )


if __name__ == "__main__":
    for width in (0.4, 0.8, 1.2):
        print(width, run(width, range(500)))
