"""Tests for structured similarity and the cold-start cascade.

Scoring and tier classification are pure functions, so they are tested
directly; the SQL that feeds them needs a live Postgres and is exercised in
the integration path.
"""

from __future__ import annotations

import unittest
from datetime import date

from core.brewing import ShotRecord, value_of
from core.retrieval import (
    BeanFeatures,
    canonical_process,
    classify_tier,
    days_off_roast,
    similarity,
)


class TestSimilarity(unittest.TestCase):
    def test_an_identical_coffee_scores_the_ceiling(self) -> None:
        a = BeanFeatures(
            roast_level_ord=2, process="Washed", origin="Kenya", days_since_roast=10
        )
        self.assertAlmostEqual(similarity(a, a), 0.60, places=6)
        self.assertGreater(similarity(a, a), value_of("bean_offset_floor"))

    def test_roast_distance_reduces_the_score(self) -> None:
        light = BeanFeatures(roast_level_ord=1)
        dark = BeanFeatures(roast_level_ord=5)
        medium = BeanFeatures(roast_level_ord=3)
        self.assertGreater(similarity(light, medium), similarity(light, dark))

    def test_regional_origins_partially_match(self) -> None:
        kenya = BeanFeatures(origin="Kenya")
        ethiopia = BeanFeatures(origin="Ethiopia")
        brazil = BeanFeatures(origin="Brazil")
        self.assertGreater(similarity(kenya, ethiopia), similarity(kenya, brazil))

    def test_a_closer_age_scores_higher(self) -> None:
        week, fortnight, month = (
            BeanFeatures(days_since_roast=days) for days in (7, 14, 35)
        )
        self.assertGreater(similarity(week, fortnight), similarity(week, month))
        self.assertEqual(similarity(week, month), 0.0)

    def test_process_aliases_are_canonicalised(self) -> None:
        self.assertEqual(canonical_process("Fully Washed"), "washed")
        self.assertEqual(canonical_process("natural"), "natural")
        self.assertEqual(canonical_process("Pulped Natural"), "honey")
        self.assertIsNone(canonical_process("Who knows"))

    def test_unknown_fields_never_award_credit(self) -> None:
        """Missing data must not look like agreement."""
        known = BeanFeatures(roast_level_ord=3, process="Washed", origin="Kenya")
        unknown = BeanFeatures()
        self.assertEqual(similarity(known, unknown), 0.0)


class TestDaysOffRoast(unittest.TestCase):
    def test_age_is_counted_from_the_roast_date(self) -> None:
        self.assertEqual(days_off_roast(date(2026, 9, 1), date(2026, 9, 11)), 10)
        self.assertIsNone(days_off_roast(None, date(2026, 9, 11)))

    def test_a_shot_from_an_earlier_bag_has_no_known_age(self) -> None:
        """A newer bag moves the coffee's roast date past its older shots."""
        self.assertIsNone(days_off_roast(date(2026, 9, 12), date(2026, 9, 11)))


class TestColdStartCascade(unittest.TestCase):
    def _shot(self, clicks: float, bean_id: int = 1) -> ShotRecord:
        return ShotRecord(
            dose_g=18.0,
            bean_id=bean_id,
            grind_clicks=clicks,
            yield_g=36.0,
            time_s=28.0,
        )

    def test_no_data_and_no_hardware_is_tier_e(self) -> None:
        """The state every one of this user's setups is in today."""
        self.assertEqual(classify_tier([], bean_id=1, has_hardware_caps=False), "E")

    def test_no_data_but_known_hardware_is_tier_d(self) -> None:
        self.assertEqual(classify_tier([], bean_id=1, has_hardware_caps=True), "D")

    def test_one_shot_is_tier_c(self) -> None:
        self.assertEqual(
            classify_tier([self._shot(33)], bean_id=1, has_hardware_caps=True), "C"
        )

    def test_three_shots_on_other_beans_is_tier_b(self) -> None:
        shots = [self._shot(33, 2), self._shot(35, 3), self._shot(37, 4)]
        self.assertEqual(classify_tier(shots, bean_id=1, has_hardware_caps=True), "B")

    def test_three_shots_on_this_bean_at_two_settings_is_tier_a(self) -> None:
        shots = [self._shot(33, 1), self._shot(35, 1), self._shot(35, 1)]
        self.assertEqual(classify_tier(shots, bean_id=1, has_hardware_caps=True), "A")

    def test_repeats_at_one_setting_do_not_reach_tier_a(self) -> None:
        # Three shots, all at the same click: no slope information.
        shots = [self._shot(33, 1) for _ in range(3)]
        self.assertEqual(classify_tier(shots, bean_id=1, has_hardware_caps=True), "B")

    def test_incomplete_shots_are_ignored(self) -> None:
        partial = ShotRecord(dose_g=18.0, grind_clicks=33.0)
        self.assertEqual(
            classify_tier([partial], bean_id=1, has_hardware_caps=False), "E"
        )


if __name__ == "__main__":
    unittest.main()
