"""The coffee's own memory: docs/science.md#best-shot."""

from __future__ import annotations

import unittest
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from core.brewing import (
    GrinderCaps,
    MachineCaps,
    Recipe,
    ShotRecord,
    beta_prior,
    target_for,
)
from core.calibration import fit_gamma, fit_setup
from core.next_step import best_setting, corrected_recipe

DF64 = GrinderCaps(0.0, 90.0, 1.0, 10.0, "lower_is_finer")
PID = MachineCaps(basket_size_g=17.5, temp_controllable=True)
TARGET = target_for()


def shot(
    clicks: float, time_s: float, taste: Any, rating: int | None, **kw: Any
) -> Any:
    base = ShotRecord(
        18.0,
        bean_id=1,
        grind_clicks=clicks,
        yield_g=36.0,
        time_s=time_s,
        taste_axis=taste,
        rating=rating,
        brew_temp_c=93.0,
    )
    return replace(base, **kw)


def advise(shots: Sequence[ShotRecord], **kw: Any) -> Recipe:
    """Shots newest first, as the database returns them."""
    fit = fit_setup(shots, DF64, beta_prior(DF64), bean_id=1)
    return corrected_recipe(shots, TARGET, DF64, PID, fit, **kw)


class TestReturningToTheBest(unittest.TestCase):
    def test_a_worse_shot_elsewhere_goes_back_to_the_best_recipe(self) -> None:
        """The case that prompted it: 31 was 5/5, 35 bitter, and 35 was repeated."""
        best = shot(31, 28, "balanced", 5, dose_g=16.0, yield_g=35.0, brew_temp_c=92.0)
        last = shot(35, 23, "bitter", 4, dose_g=16.5, yield_g=33.5)
        r = advise([last, best])
        self.assertEqual(r.step, "return_to_best")
        self.assertEqual((r.grind_clicks, r.dose_g, r.yield_g), (31, 16.0, 35.0))
        self.assertEqual((r.target_time_s, r.brew_temp_c), (28, 92.0))
        self.assertIn("go back to 31", r.grind_note or "")

    def test_a_lower_rating_goes_back_even_when_it_tasted_right(self) -> None:
        r = advise([shot(33, 20, "balanced", 4), shot(30, 23, "balanced", 5)])
        self.assertEqual((r.step, r.grind_clicks), ("return_to_best", 30))

    def test_a_heavier_dose_carries_the_grind_coarser(self) -> None:
        shots = [shot(35, 20, "bitter", 3), shot(30, 25, "balanced", 5, dose_g=16.0)]
        r = advise(shots, dose_g=18.0)
        assert r.grind_clicks is not None
        self.assertEqual(r.step, "return_to_best")
        self.assertGreater(r.grind_clicks, 30)
        self.assertEqual(r.yield_g, 40.5)  # the best shot's own 1:2.25

    def test_one_lucky_puck_does_not_outweigh_the_repeats(self) -> None:
        shots = [
            shot(31, 20, "bitter", 2),
            shot(31, 20, "bitter", 2),
            shot(31, 28, "balanced", 5),
            shot(33, 22, "balanced", 4),
        ]
        best = best_setting(shots, DF64)
        assert best is not None
        self.assertEqual(best.key[0], 33)

    def test_a_failure_at_the_best_setting_itself_is_corrected(self) -> None:
        shots = [
            shot(31, 12, "sour", 2),
            shot(31, 27, "balanced", 5),
            shot(31, 27, "balanced", 5),
        ]
        self.assertIsNone(advise(shots).step)

    def test_no_shot_that_tasted_right_means_nothing_to_return_to(self) -> None:
        self.assertIsNone(
            advise([shot(35, 20, "bitter", 4), shot(33, 22, "sour", 5)]).step
        )


class TestTheSmallExperiment(unittest.TestCase):
    def test_four_out_of_five_moves_one_step_and_nothing_else(self) -> None:
        r = advise([shot(33, 20, "balanced", 4)])
        self.assertEqual((r.step, r.grind_clicks), ("experiment", 32))
        self.assertEqual((r.dose_g, r.yield_g, r.brew_temp_c), (18.0, 36.0, 93.0))

    def test_a_slow_shot_experiments_coarser(self) -> None:
        r = advise([shot(27, 33, "balanced", 4)])
        self.assertEqual((r.step, r.grind_clicks), ("experiment", 28))

    def test_a_tried_setting_is_not_proposed_again_and_the_search_ends(self) -> None:
        after_bad = [shot(32, 24, "bitter", 3), shot(33, 20, "balanced", 4)]
        self.assertEqual(advise(after_bad).step, "return_to_best")
        back = [shot(33, 20, "balanced", 4), *after_bad]
        self.assertEqual(advise(back).grind_clicks, 34)
        both = [shot(33, 20, "balanced", 4), shot(34, 18, "sour", 3), *back]
        settled = advise(both)
        self.assertEqual((settled.step, settled.grind_clicks), (None, 33))

    def test_a_top_score_is_kept(self) -> None:
        shots = [shot(30, 21, "balanced", 4), shot(30, 23, "balanced", 5)]
        r = advise(shots)
        self.assertEqual((r.step, r.grind_clicks), (None, 30))
        self.assertEqual(r.target_time_s, 23)  # the 5/5's recipe, not the last's

    def test_keeping_a_good_cup_keeps_its_temperature(self) -> None:
        """96 C is outside the band for a coffee of unknown roast."""
        for rating in (5, None):
            r = advise([shot(27, 25, "balanced", rating, brew_temp_c=96.0)])
            self.assertEqual((r.grind_clicks, r.brew_temp_c), (27, 96.0))

    def test_no_experiment_without_a_rating_on_fresh_coffee_or_a_new_dose(
        self,
    ) -> None:
        self.assertIsNone(advise([shot(33, 20, "balanced", None)]).step)
        good = [shot(33, 20, "balanced", 4)]
        self.assertIsNone(advise(good, days_since_roast=3).step)
        self.assertIsNone(advise(good, dose_g=17.0).step)

    def test_it_stays_inside_the_dial(self) -> None:
        r = advise([shot(0, 20, "balanced", 4)])
        self.assertEqual(r.grind_clicks, 1)


class TestDosePairsAreWeightedByPrecision(unittest.TestCase):
    def test_half_a_gram_of_noise_does_not_move_the_exponent(self) -> None:
        shots = [
            shot(31, 28, None, 4, dose_g=16.0),
            shot(31, 36, None, 4, dose_g=16.5),
        ]
        gamma, fitted, weight, pairs = fit_gamma(shots, beta_prior(DF64), 2.0)
        assert fitted is not None
        self.assertGreater(fitted, 5.0)
        self.assertEqual(pairs, 1)
        self.assertLess(weight, 0.05)
        self.assertAlmostEqual(gamma, 2.0, delta=0.3)


if __name__ == "__main__":
    unittest.main()
