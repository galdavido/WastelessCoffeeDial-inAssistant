"""The coffee's own memory: docs/science.md#best-shot."""

from __future__ import annotations

import math
import unittest
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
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
from core.next_step import best_recipe, corrected_recipe, proven_time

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

    def test_a_heavier_dose_carries_the_grind_coarser(self) -> None:
        shots = [shot(35, 20, "bitter", 3), shot(30, 25, "balanced", 5, dose_g=16.0)]
        r = advise(shots, dose_g=18.0)
        assert r.grind_clicks is not None
        self.assertEqual(r.step, "return_to_best")
        self.assertGreater(r.grind_clicks, 30)
        self.assertEqual(r.yield_g, 41.4)  # 1:2.25 counts as the engine's 1:2.3

    def test_no_shot_that_tasted_right_means_nothing_to_return_to(self) -> None:
        self.assertIsNone(
            advise([shot(35, 20, "bitter", 4), shot(33, 22, "sour", 5)]).step
        )


class TestProvenTime(unittest.TestCase):
    """The mark on the timer's ring, beside the usual band."""

    def test_a_recipe_repeated_marks_its_own_time(self) -> None:
        shots = [shot(35, 23, "bitter", 4), shot(31, 29, "balanced", 5)]
        self.assertEqual(proven_time(advise(shots), shots, DF64), 29)

    def test_a_recipe_aimed_at_the_band_marks_the_best_time(self) -> None:
        shots = [shot(31, 27, "balanced", 5)]
        banded = Recipe(18.0, target_time_lo_s=25.0, target_time_s=30.0)
        self.assertEqual(proven_time(banded, shots, DF64), 27)

    def test_nothing_that_tasted_right_marks_nothing(self) -> None:
        shots = [shot(35, 20, "bitter", 2)]
        self.assertIsNone(proven_time(advise(shots), shots, DF64))
        self.assertIsNone(proven_time(advise(shots), [], DF64))


def cups(count: int, one: ShotRecord) -> list[ShotRecord]:
    """The same cup pulled again: equal rows, but separate ones."""
    return [replace(one) for _ in range(count)]


def good(clicks: float, rating: int | None = 4, **kw: Any) -> ShotRecord:
    return shot(clicks, 27, "balanced", rating, **kw)


class TestChoosingTheBest(unittest.TestCase):
    def _best(self, *shots: ShotRecord) -> float | None:
        best = best_recipe(shots, 0.8, 0.8)
        assert best is not None
        return best.shot.grind_clicks

    def test_with_one_cup_each_the_higher_rating_wins(self) -> None:
        self.assertEqual(self._best(good(33), good(30, 5)), 30)

    def test_a_single_top_score_waits_behind_a_proven_recipe(self) -> None:
        proven = cups(3, good(32))
        self.assertEqual(self._best(*proven, good(31, 5)), 32)
        self.assertEqual(self._best(*proven, good(31, 5), good(31, 5)), 31)

    def test_one_lucky_puck_does_not_outweigh_the_repeats(self) -> None:
        bad = shot(31, 20, "bitter", 2)
        self.assertEqual(self._best(bad, bad, good(31, 5), good(33)), 33)

    def test_an_equal_newcomer_does_not_displace_the_recipe_it_was_tried_against(
        self,
    ) -> None:
        self.assertEqual(self._best(*cups(2, good(32)), *cups(2, good(33))), 33)

    def test_nothing_tasted_or_nothing_right_is_no_best(self) -> None:
        self.assertIsNone(best_recipe([shot(33, 27, None, None)], 0.8, 0.8))
        self.assertIsNone(best_recipe([shot(33, 27, "sour", 5)], 0.8, 0.8))


class TestAfterACupElsewhere(unittest.TestCase):
    PROVEN = (good(33), good(33))

    def _after(self, *cups: ShotRecord) -> Recipe:
        return advise([*cups, *self.PROVEN])

    def test_a_slightly_worse_cup_is_tasted_again(self) -> None:
        r = self._after(shot(32, 27, "bitter", 3))
        self.assertEqual((r.step, r.grind_clicks), (None, 32))

    def test_a_clearly_worse_cup_goes_back_at_once(self) -> None:
        for cup in (shot(32, 27, "sour", 2), shot(32, 27, "very_sour", None)):
            r = self._after(cup)
            self.assertEqual((r.step, r.grind_clicks), ("return_to_best", 33))

    def test_an_untasted_cup_that_missed_the_time_goes_back(self) -> None:
        self.assertEqual(self._after(shot(32, 15, None, None)).step, "return_to_best")

    def test_an_equal_recipe_gets_two_cups_and_no_more(self) -> None:
        r = self._after(good(32), good(32))
        self.assertEqual((r.step, r.grind_clicks), ("return_to_best", 33))

    def test_a_consistent_taster_needs_one_cup(self) -> None:
        history = [shot(32, 27, "bitter", 3), *self.PROVEN]
        other = cups(7, good(40, bean_id=2))
        r = advise(history, setup_history=[*history, *other])
        self.assertEqual((r.step, r.grind_clicks), ("return_to_best", 33))

    def test_the_best_may_be_the_same_click_at_another_yield(self) -> None:
        long = good(33, yield_g=41.4)
        r = advise([shot(33, 27, "sour", 2), long, long])
        self.assertEqual((r.step, r.grind_clicks), ("return_to_best", 33))
        self.assertEqual(r.yield_g, 41.4)


class TestTheSmallExperiment(unittest.TestCase):
    def test_a_single_good_cup_is_confirmed_first(self) -> None:
        r = advise([shot(33, 20, "balanced", 4)])
        self.assertEqual((r.step, r.grind_clicks, r.yield_g), (None, 33, 36.0))

    def test_a_confirmed_four_moves_one_step_and_nothing_else(self) -> None:
        r = advise(cups(2, shot(33, 20, "balanced", 4)))
        self.assertEqual((r.step, r.grind_clicks), ("experiment", 32))
        self.assertEqual((r.dose_g, r.yield_g, r.brew_temp_c), (18.0, 36.0, 93.0))

    def test_a_slow_recipe_experiments_coarser(self) -> None:
        r = advise(cups(2, shot(27, 33, "balanced", 4)))
        self.assertEqual((r.step, r.grind_clicks), ("experiment", 28))

    def test_a_lone_top_score_is_the_next_experiment(self) -> None:
        r = advise([*cups(3, good(32)), good(31, 5, yield_g=38.0)])
        self.assertEqual((r.step, r.grind_clicks), ("experiment", 31))
        self.assertEqual(r.yield_g, 38.0)

    def test_a_confirmed_top_score_is_kept(self) -> None:
        r = advise([shot(30, 21, "balanced", 5), shot(30, 23, "balanced", 5)])
        self.assertEqual((r.step, r.grind_clicks), (None, 30))
        self.assertEqual(r.target_time_s, 21)

    def test_one_sour_cup_does_not_move_a_proven_top_score(self) -> None:
        r = advise([shot(31, 27, "sour", 2), *cups(2, good(31, 5))])
        self.assertEqual((r.step, r.grind_clicks, r.yield_g), (None, 31, 36.0))

    def test_keeping_a_good_cup_keeps_its_temperature(self) -> None:
        """96 C is outside the band for a coffee of unknown roast."""
        for rating in (5, None):
            r = advise(cups(2, shot(27, 25, "balanced", rating, brew_temp_c=96.0)))
            self.assertEqual((r.grind_clicks, r.brew_temp_c), (27, 96.0))

    def test_no_experiment_without_a_rating_on_fresh_coffee_or_a_new_dose(
        self,
    ) -> None:
        self.assertIsNone(advise(cups(2, good(33, None))).step)
        history = cups(2, good(33))
        self.assertIsNone(advise(history, days_since_roast=3).step)
        self.assertIsNone(advise(history, dose_g=17.0).step)

    def test_it_stays_inside_the_dial(self) -> None:
        r = advise(cups(2, shot(0, 20, "balanced", 4)))
        self.assertEqual(r.grind_clicks, 1)

    def test_one_mild_failure_is_retried_after_the_other_side(self) -> None:
        history = [*cups(3, good(33)), shot(32, 27, "sour", 2)]
        first = advise(history)
        self.assertEqual((first.step, first.grind_clicks), ("experiment", 34))
        r = advise([*history, good(34), good(34)])
        self.assertEqual((r.step, r.grind_clicks), ("experiment", 32))

    def test_a_clear_failure_is_never_retried(self) -> None:
        history = [
            *cups(3, good(33)),
            shot(32, 27, "very_sour", None),
            *cups(2, good(34)),
        ]
        r = advise(history)
        self.assertEqual((r.step, r.grind_clicks), (None, 33))

    def test_the_search_always_ends(self) -> None:
        def worse(taste: str, rating: int) -> Callable[[float], tuple[str, int]]:
            return lambda clicks: ("balanced", 4) if clicks == 33 else (taste, rating)

        for answer in (
            worse("balanced", 4),
            worse("sour", 2),
            worse("balanced", 3),
            worse("bitter", 3),
        ):
            history = [good(33)]
            recipes: list[tuple[Any, ...]] = []
            for _ in range(20):
                r = advise(history)
                assert r.grind_clicks is not None and r.yield_g is not None
                recipes.append((r.grind_clicks, r.dose_g, r.yield_g, r.brew_temp_c))
                taste, rating = answer(r.grind_clicks)
                # Finer runs slower, or it would look like channeling.
                time_s = 27 * math.exp(beta_prior(DF64) * (r.grind_clicks - 33))
                history.insert(
                    0, shot(r.grind_clicks, time_s, taste, rating, yield_g=r.yield_g)
                )
            self.assertEqual(set(recipes[-5:]), {(33, 18.0, 36.0, 93.0)})
            for clicks in (32, 34):
                tried = sum(1 for s in history if s.grind_clicks == clicks)
                self.assertTrue(0 < tried <= 3, tried)


class TestSequences(unittest.TestCase):
    """Shot after shot, each pulled as advised: where single steps hide loops."""

    def _pull(
        self,
        history: list[ShotRecord],
        answer: Callable[[float, float], tuple[Any, int | None]],
        count: int,
        overshoot: float = 0.0,
    ) -> list[Recipe]:
        recipes: list[Recipe] = []
        for _ in range(count):
            r = advise(history)
            assert r.grind_clicks is not None and r.yield_g is not None
            recipes.append(r)
            yield_g = r.yield_g + overshoot
            time_s = 13.5 * math.exp(beta_prior(DF64) * (r.grind_clicks - 33))
            taste, rating = answer(r.grind_clicks, yield_g)
            history.insert(
                0,
                shot(
                    r.grind_clicks,
                    time_s * yield_g / 18.0,
                    taste,
                    rating,
                    yield_g=yield_g,
                ),
            )
        return recipes

    def test_a_best_recipe_at_the_short_end_is_kept(self) -> None:
        """32.4 / 18 is a hair under 1.8, and 32 g is what a scale shows."""

        def answer(clicks: float, yield_g: float) -> tuple[Any, int]:
            return ("bitter", 3) if clicks != 33 or yield_g > 34 else ("balanced", 4)

        for overshoot in (0.0, -0.4):
            history = [shot(33, 27, "bitter", 3), shot(33, 27, "bitter", 3)]
            recipes = self._pull(history, answer, 25, overshoot)
            self.assertEqual(
                {(r.grind_clicks, r.yield_g) for r in recipes[-6:]}, {(33, 32.4)}
            )

    def test_a_constant_overshoot_does_not_creep_into_the_target(self) -> None:
        def untasted(clicks: float, yield_g: float) -> tuple[Any, int | None]:
            return None, None

        def liked(clicks: float, yield_g: float) -> tuple[Any, int | None]:
            return "balanced", 5

        for answer in (untasted, liked):
            recipes = self._pull([good(33, 5)], answer, 12, 1.0)
            self.assertEqual({r.yield_g for r in recipes}, {36.0})

    def test_a_complaint_every_other_cup_is_acted_on(self) -> None:
        history = [
            shot(33, 27, "sour" if n % 2 == 0 else "balanced", 3) for n in range(5)
        ]
        r = advise(history)
        assert r.yield_g is not None
        self.assertGreater(r.yield_g, 36.0)

    def test_tastes_that_never_agree_point_at_the_puck(self) -> None:
        history = [
            shot(33, 27, "sour" if n % 2 == 0 else "bitter", 3) for n in range(5)
        ]
        r = advise(history)
        self.assertEqual((r.grind_clicks, r.yield_g), (33, 36.0))
        self.assertIn("puck", r.grind_note or "")

    def test_an_old_favourite_that_now_tastes_off_is_not_returned_to(self) -> None:
        now = datetime(2026, 12, 27, tzinfo=UTC)
        old = [good(33, 5, created_at=now - timedelta(days=60)) for _ in range(5)]
        sour = [shot(33, 27, "sour", 2, created_at=now) for _ in range(2)]
        better = [good(33, yield_g=41.4, created_at=now) for _ in range(2)]
        r = advise([*better, *sour, *old])
        self.assertNotEqual(r.step, "return_to_best")
        self.assertEqual(r.yield_g, 41.4)

    def test_a_best_outside_the_ratio_band_is_not_chased(self) -> None:
        r = advise([shot(33, 27, "bitter", 2), *cups(2, good(33, 5, yield_g=28.0))])
        self.assertIsNone(r.step)


class TestASteplessDial(unittest.TestCase):
    """The DF64 sets any position and is read to 0.1; 0.1 is one micron."""

    STEPLESS = replace(DF64, step_clicks=0.1)

    def _advise(self, *shots: ShotRecord, **kw: Any) -> Recipe:
        fit = fit_setup(shots, self.STEPLESS, beta_prior(self.STEPLESS), bean_id=1)
        return corrected_recipe(shots, TARGET, self.STEPLESS, PID, fit, **kw)

    def test_cups_a_few_microns_apart_are_one_recipe(self) -> None:
        r = self._advise(good(27, 5), good(26.6, 5))
        self.assertEqual((r.step, r.grind_clicks), (None, 27))
        r = self._advise(good(27, 4), good(26.6, 5))
        self.assertEqual((r.step, r.grind_clicks), (None, 26.6))

    def test_an_experiment_still_moves_far_enough_to_taste(self) -> None:
        r = self._advise(good(26.6), good(26.6))
        self.assertEqual(r.step, "experiment")
        self.assertIn(r.grind_clicks, (25.6, 27.6))

    def test_a_neighbour_already_tried_nearby_is_not_new(self) -> None:
        tried = [shot(c, 27, "very_sour", None) for c in (25.9, 27.4)]
        r = self._advise(good(26.6), good(26.6), *tried)
        self.assertEqual((r.step, r.grind_clicks), (None, 26.6))


class TestReturnNotes(unittest.TestCase):
    """The note is shown to the user and handed to the rationale as fact."""

    BEST = (good(33), good(33))

    def _note(self, *shots: ShotRecord) -> str:
        r = advise([*shots, *self.BEST])
        self.assertEqual(r.step, "return_to_best")
        return r.grind_note or ""

    def test_only_a_worse_recipe_is_called_worse(self) -> None:
        self.assertIn("not as good", self._note(shot(32, 27, "balanced", 1)))
        equal = self._note(good(32), good(32))
        self.assertNotIn("not as good", equal)
        self.assertIn("not clearly better after 2 cups", equal)

    def test_a_taste_and_a_missed_time_are_named(self) -> None:
        self.assertIn("tasted sour", self._note(shot(32, 27, "very_sour", None)))
        self.assertIn("missed the time", self._note(shot(32, 15, None, None)))

    def test_what_differs_at_the_same_click_is_named(self) -> None:
        bad = shot(33, 27, "very_sour", None, yield_g=41.4, brew_temp_c=94.0)
        self.assertIn("shorter yield", self._note(bad))
        hot = shot(33, 27, "very_bitter", None, brew_temp_c=94.0)
        self.assertIn("at 93 C", self._note(hot))

    def test_one_cup_is_not_called_several(self) -> None:
        other = [good(40, 5, bean_id=2) for _ in range(9)]
        history = [good(31, 5)]
        r = advise(history, setup_history=[*history, *other])
        self.assertIn("best recipe", r.grind_note or "")
        self.assertNotIn("more than one cup", r.grind_note or "")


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
