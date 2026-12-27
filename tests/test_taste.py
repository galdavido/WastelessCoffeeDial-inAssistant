"""Taste as a noisy measurement: docs/science.md#taste-noise."""

from __future__ import annotations

import math
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from core.brewing import ShotRecord, TasteReading
from core.taste import (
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
    taste_score,
)

NOW = datetime(2026, 12, 27, tzinfo=UTC)


def shot(taste: Any = None, rating: int | None = None, **kw: Any) -> ShotRecord:
    base = ShotRecord(
        18.0,
        bean_id=1,
        grind_clicks=33.0,
        yield_g=36.0,
        time_s=27.0,
        taste_axis=taste,
        rating=rating,
    )
    return replace(base, **kw)


class TestSameRecipe(unittest.TestCase):
    def test_hand_weighed_yields_are_one_recipe_and_a_longer_shot_is_not(self) -> None:
        self.assertTrue(same_recipe(shot(yield_g=35.4), shot(yield_g=36.8)))
        self.assertTrue(same_recipe(shot(yield_g=35.0), shot(yield_g=37.0)))
        self.assertFalse(same_recipe(shot(yield_g=36.0), shot(yield_g=41.4)))
        self.assertFalse(same_recipe(shot(yield_g=36.0), shot(yield_g=32.4)))

    def test_a_fraction_of_a_gram_never_splits_a_recipe(self) -> None:
        """37.8 g counts as 1:2 and 38 g does not, yet they are one recipe."""
        self.assertTrue(same_recipe(shot(yield_g=37.8), shot(yield_g=38.0)))

    def test_one_degree_is_another_recipe_and_an_unknown_one_is_not(self) -> None:
        at_93 = shot(brew_temp_c=93.0)
        self.assertFalse(same_recipe(at_93, shot(brew_temp_c=94.0)))
        self.assertTrue(same_recipe(at_93, shot()))

    def test_another_coffee_click_or_dose_is_another_recipe(self) -> None:
        for other in (
            shot(bean_id=2),
            shot(grind_clicks=32.0),
            shot(dose_g=18.5, yield_g=37.0),
        ):
            self.assertFalse(same_recipe(shot(), other))

    def test_a_shot_missing_its_grind_or_yield_matches_only_itself(self) -> None:
        for field in ("grind_clicks", "yield_g"):
            partial = shot(**{field: None})
            self.assertTrue(same_recipe(partial, partial))
            self.assertFalse(same_recipe(partial, shot(**{field: None})))
            self.assertFalse(same_recipe(partial, shot()))

    def test_groups_keep_the_input_order(self) -> None:
        a1, b, a2 = shot("sour"), shot(grind_clicks=30.0), shot("balanced")
        self.assertEqual(group_recipes([a1, b, a2]), [(a1, a2), (b,)])


class TestScores(unittest.TestCase):
    def test_score_and_quality_of_one_tasting(self) -> None:
        dry = {"astringent": True}
        cases: list[tuple[ShotRecord, int | None, float | None]] = [
            (shot("balanced"), 0, 4),
            (shot("balanced", 5), 0, 5),
            (shot("balanced", 5, **dry), 1, 3),
            (shot(**dry), 1, 3),
            (shot("sour"), -1, 3),
            (shot("sour", 2), -1, 2),
            (shot("sour", 5), -1, 3),
            (shot("sour", **dry), -1, 3),
            (shot("bitter", **dry), 2, 1),
            (shot("bitter", 4, **dry), 2, 2),
            (shot("very_sour"), -2, 1),
            (shot("very_bitter"), 2, 1),
            (shot(None, 5), 0, 5),
            (shot(None, 3), None, 3),
            (shot(), None, None),
        ]
        for s, score, q in cases:
            with self.subTest(taste=s.taste_axis, dry=s.astringent, rating=s.rating):
                self.assertEqual(taste_score(s), score)
                self.assertEqual(quality(s), q)

    def test_only_an_unmistakable_complaint_is_clear(self) -> None:
        self.assertTrue(clear_complaint(shot("very_sour")))
        self.assertTrue(clear_complaint(shot("bitter", astringent=True)))
        self.assertFalse(clear_complaint(shot("sour", 1)))
        self.assertFalse(clear_complaint(shot("bitter")))


class TestReadTaste(unittest.TestCase):
    def _read(self, noise: float, *tastes: Any) -> TasteReading:
        shots = [shot(t) for t in tastes]
        return read_taste(shots[0], shots, noise)

    def test_verdicts(self) -> None:
        cases: list[tuple[float, tuple[str | None, ...], str, int]] = [
            (0.8, ("sour",), "unclear", 0),
            (0.8, ("sour", "sour"), "off", -1),
            (0.8, ("very_sour",), "off", -1),
            (0.8, ("bitter", "bitter"), "off", 1),
            (0.8, ("balanced",), "promising", 0),
            (0.8, ("balanced", "balanced"), "confirmed", 0),
            (0.8, ("sour", "bitter"), "unclear", 0),
            (0.8, (None, "sour", "sour"), "off", -1),
            (0.8, (None,), "untasted", 0),
            (0.6, ("sour",), "off", -1),
            (1.0, ("sour", "sour"), "unclear", 0),
            (1.0, ("sour", "sour", "sour"), "off", -1),
        ]
        for noise, tastes, verdict, side in cases:
            with self.subTest(noise=noise, tastes=tastes):
                reading = self._read(noise, *tastes)
                self.assertEqual((reading.verdict, reading.side), (verdict, side))

    def test_counts_cover_only_the_tasted_shots(self) -> None:
        reading = self._read(0.8, None, "sour", "sour")
        self.assertEqual((reading.tastings, reading.agreeing), (2, 2))

    def test_drying_needs_half_of_the_bitter_cups(self) -> None:
        dry = shot("bitter", astringent=True)
        self.assertTrue(read_taste(dry, [dry], 0.8).drying)
        plain = shot("bitter")
        self.assertTrue(read_taste(dry, [dry, plain], 0.8).drying)
        self.assertFalse(read_taste(dry, [dry, plain, plain], 0.8).drying)

    def test_a_tasting_counts_for_fourteen_days(self) -> None:
        last = shot("sour", created_at=NOW)
        for older, verdict in (
            (shot("sour", created_at=NOW - timedelta(days=15)), "unclear"),
            (shot("sour", created_at=NOW - timedelta(days=13)), "off"),
            (shot("sour"), "off"),
        ):
            self.assertEqual(read_taste(last, [last, older], 0.8).verdict, verdict)

    def test_the_last_shot_counts_even_if_the_history_omits_it(self) -> None:
        self.assertEqual(read_taste(shot("very_sour"), [], 0.8).verdict, "off")


class TestLowRatingsWithoutATaste(unittest.TestCase):
    def test_a_low_last_rating_is_not_overruled_by_older_praise(self) -> None:
        low = [shot(None, 1) for _ in range(2)]
        praise = [shot("balanced", 4) for _ in range(2)]
        reading = read_taste(low[0], [*low, *praise], 0.8)
        self.assertEqual(reading.verdict, "untasted")

    def test_half_low_ratings_keep_a_recipe_from_being_confirmed(self) -> None:
        shots = [shot("balanced", 4), shot("balanced", 4), shot(None, 1), shot(None, 2)]
        self.assertEqual(read_taste(shots[0], shots, 0.8).verdict, "unclear")


class TestNoise(unittest.TestCase):
    def test_without_repeats_it_is_the_prior(self) -> None:
        for noise in (taste_noise, rating_noise):
            self.assertAlmostEqual(noise([]), 0.8)
            self.assertAlmostEqual(noise([shot("sour", 2)]), 0.8)

    def test_agreement_lowers_it_down_to_the_floor(self) -> None:
        same = shot("balanced", 4)
        for noise in (taste_noise, rating_noise):
            self.assertAlmostEqual(noise([same] * 7), math.sqrt(8 * 0.64 / 14))
            self.assertAlmostEqual(noise([same] * 20), 0.5)

    def test_disagreement_raises_it(self) -> None:
        self.assertGreater(taste_noise([shot("sour"), shot("bitter")] * 4), 0.8)
        self.assertGreater(rating_noise([shot(None, 1), shot(None, 5)] * 4), 0.8)

    def test_two_coffees_are_never_repeats_of_each_other(self) -> None:
        shots = [shot("very_sour", 1), shot("very_bitter", 5, bean_id=2)]
        self.assertAlmostEqual(taste_noise(shots), 0.8)


class TestBeats(unittest.TestCase):
    def _estimate(self, *ratings: int) -> Estimate:
        shots = [shot(None, r) for r in ratings]
        estimate = estimate_quality(shots, 0.8)
        assert estimate is not None
        return estimate

    def test_a_single_top_score_does_not_displace_two_good_ones(self) -> None:
        good = self._estimate(4, 4)
        self.assertFalse(beats(self._estimate(5), good))
        self.assertTrue(beats(self._estimate(5, 5), good))

    def test_a_slightly_worse_cup_takes_two_and_a_bad_one_takes_one(self) -> None:
        good = self._estimate(4, 4)
        self.assertTrue(beats(good, self._estimate(2)))
        self.assertFalse(beats(good, self._estimate(3)))
        self.assertTrue(beats(good, self._estimate(3, 3)))

    def test_untasted_shots_have_no_estimate(self) -> None:
        self.assertIsNone(estimate_quality([shot()], 0.8))


if __name__ == "__main__":
    unittest.main()
