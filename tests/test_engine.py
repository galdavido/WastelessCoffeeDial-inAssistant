"""engine.py's own decisions, apart from the brewing maths it calls.

The first-shot branch is exercised with no history, so the bean-feature
lookup never reaches a database and these stay pure.
"""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from _fixtures import K6, MACHINE_18G
from core.brewing import (
    Basis,
    Recipe,
    ShotRecord,
    beta_prior,
    fresh_note,
    target_for,
    value_of,
)
from core.calibration import fit_setup
from core.engine import (
    EngineResult,
    _first_shot_recipe,  # pyright: ignore[reportPrivateUsage]
    recommend,
)
from database.models import Bean, BrewSetup, Equipment

TARGET = target_for()


def _first_shot(days: int | None) -> tuple[Recipe, Basis, str | None]:
    calibration = fit_setup([], K6, beta_prior(K6))
    bean = SimpleNamespace(
        id=1,
        roast_level_ord=3,
        process="Washed",
        origin="Kenya",
        roast_date=None if days is None else date.today() - timedelta(days=days),
    )
    return _first_shot_recipe(
        None,  # type: ignore[arg-type]
        "owner",
        TARGET,
        K6,
        MACHINE_18G,
        calibration,
        bean,  # type: ignore[arg-type]
        days,
        18.0,
    )


class TestFirstShotOnFreshCoffee(unittest.TestCase):
    """docs/science.md#fresh-band: the warning holds on a first shot too."""

    def test_a_fresh_coffee_is_warned_about(self) -> None:
        recipe, basis, _ = _first_shot(3)
        self.assertEqual(basis, "prior")
        self.assertIn(fresh_note(3), recipe.notes)

    def test_a_rested_or_undated_coffee_is_not(self) -> None:
        rested = int(value_of("degas_rest_days"))
        for days in (rested, 20, None):
            recipe, _, _ = _first_shot(days)
            self.assertFalse(
                any("days off roast" in note for note in recipe.notes), days
            )

    def test_the_warning_changes_no_number(self) -> None:
        fresh, _, _ = _first_shot(3)
        rested, _, _ = _first_shot(20)
        self.assertEqual(fresh.grind_clicks, rested.grind_clicks)
        self.assertEqual(fresh.dose_g, rested.dose_g)
        self.assertEqual(fresh.yield_g, rested.yield_g)


def _shot(clicks: float, time_s: float, bean_id: int = 1) -> ShotRecord:
    return ShotRecord(
        dose_g=18.0,
        setup_id=1,
        bean_id=bean_id,
        grind_clicks=clicks,
        yield_g=36.0,
        time_s=time_s,
        preinfusion_s=2.0,
        pause_s=2.0,
    )


def _recommend(
    history: list[ShotRecord], bean_id: int, roasted: date | None = None
) -> EngineResult:
    """The whole pass, with the shots handed over instead of read (newest first)."""
    setup = BrewSetup(id=1, owner="me", name="Home")
    setup.grinder = Equipment(
        type="grinder",
        brand="Kingrinder",
        model="K6",
        grind_min_clicks=0,
        grind_max_clicks=180,
        grind_step_clicks=1,
        grind_um_per_click=16,
        finer_direction="lower_is_finer",
    )
    setup.machine = Equipment(type="espresso_machine", brand="A", model="B")
    bean = Bean(id=bean_id, owner="me", name="X", roast_level_ord=3, roast_date=roasted)
    with (
        patch("core.engine.fetch_calibration_shots", return_value=history),
        patch("core.engine.fetch_pulls", return_value=[]),
        patch("core.engine.fetch_bean_features", return_value={}),
    ):
        return recommend(
            None,  # type: ignore[arg-type]
            "me",
            setup,
            bean,
            None,
            18.0,
            explain=False,
        )


# Each finer setting of coffee 1 ran clearly faster: water is finding a channel.
CHANNELING = [_shot(26.0, 20.0), _shot(28.0, 22.0), _shot(30.0, 26.0)]


class TestWhenTheGrindHasNothingLeftToGive(unittest.TestCase):
    """docs/science.md: the floor holds, so pre-infusion is the next lever."""

    def test_a_longer_pre_infusion_is_tried_with_the_grind_held(self) -> None:
        # Enough shots with the same short pre-infusion for a habit.
        habit = [
            _shot(26.0, 20.0) for _ in range(int(value_of("min_shots_for_prep_advice")))
        ]
        result = _recommend([*habit, *CHANNELING], bean_id=1)

        self.assertIn("grind_channeling_floor", result.recipe.guardrails_hit)
        self.assertTrue(result.prep_experiment)
        assert result.recipe.preinfusion_s is not None
        self.assertGreaterEqual(
            result.recipe.preinfusion_s, value_of("preinfusion_min_for_relief_s")
        )
        self.assertFalse(result.recipe.prep_is_usual)
        # One lever at a time: no smaller dose is offered beside it.
        self.assertIsNone(result.suggestion)

    def test_without_a_habit_to_vary_the_smaller_dose_is_offered(self) -> None:
        result = _recommend(CHANNELING, bean_id=1)

        self.assertFalse(result.prep_experiment)
        self.assertEqual(result.recipe.preinfusion_s, 2.0)
        self.assertTrue(result.recipe.prep_is_usual)
        self.assertIsNotNone(result.suggestion)

    def test_a_new_coffee_is_held_to_the_floor_of_the_whole_setup(self) -> None:
        """It has no shots of its own to tell its limit from."""
        result = _recommend(CHANNELING, bean_id=2)

        self.assertEqual(result.bean_history, ())
        self.assertEqual(result.recipe.grind_clicks, 30.0)
        self.assertIn("grind_channeling_floor", result.recipe.guardrails_hit)


class TestFreshCoffeeAfterTheFirstShot(unittest.TestCase):
    def test_the_warning_counts_from_the_roast_date(self) -> None:
        roasted = date.today() - timedelta(days=3)
        notes = _recommend([_shot(28.0, 27.0)], bean_id=1, roasted=roasted).recipe.notes
        self.assertIn(fresh_note(3), notes)


class TestASecondReadingOfThePuck(unittest.TestCase):
    def test_a_pull_that_disagrees_with_the_pressure_build_is_explained(self) -> None:
        same = [_shot(28.0, 27.0), _shot(28.0, 28.0)]
        for last, told in ((_shot(28.0, 52.0), True), (_shot(28.0, 27.0), False)):
            notes = " ".join(_recommend([last, *same], bean_id=1).recipe.notes)
            self.assertEqual("puck prep" in notes, told, notes)


if __name__ == "__main__":
    unittest.main()
