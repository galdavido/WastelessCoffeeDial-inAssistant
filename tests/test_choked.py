"""A choked shot: nothing came out, so the grind was too fine for this coffee.

docs/science.md#choked. Pure: no database.
"""

from __future__ import annotations

import unittest
from dataclasses import replace

from _fixtures import K6
from core.brewing import GrinderCaps, Recipe, beta_prior
from core.choked import Pull, keep_off_choked


def _recipe(clicks: float | None, **fields: object) -> Recipe:
    return replace(Recipe(dose_g=18.0, grind_clicks=clicks), **fields)  # type: ignore[arg-type]


def _held(
    clicks: float | None, *pulls: Pull, caps: GrinderCaps = K6, **fields: object
) -> Recipe:
    return keep_off_choked(_recipe(clicks, **fields), caps, pulls, beta_prior(caps))


def _choked(clicks: float) -> Pull:
    return Pull(clicks, choked=True)


def _ran(clicks: float) -> Pull:
    return Pull(clicks, choked=False)


class TestKeepOffChoked(unittest.TestCase):
    """`pulls` are newest first, like every history."""

    def test_without_a_choked_shot_nothing_changes(self) -> None:
        recipe = _recipe(20.0)
        self.assertEqual(keep_off_choked(recipe, K6, [_ran(22.0)], -0.1), recipe)

    def test_the_first_recipe_after_one_is_a_full_step_coarser(self) -> None:
        held = _held(19.0, _choked(19.0))
        # The largest single move the engine makes: 0.25 / |beta|, rounded up.
        self.assertEqual(held.grind_clicks, 22.0)
        self.assertIn("grind_choked", held.guardrails_hit)
        self.assertTrue(any("choked at 19" in note for note in held.notes))

    def test_choking_again_goes_coarser_again(self) -> None:
        self.assertEqual(
            _held(19.0, _choked(22.0), _choked(19.0)).grind_clicks,
            25.0,
        )

    def test_a_recipe_already_coarser_is_left_alone(self) -> None:
        recipe = _recipe(30.0)
        self.assertEqual(keep_off_choked(recipe, K6, [_choked(19.0)], -0.1), recipe)

    def test_once_a_coarser_one_ran_only_the_choked_setting_is_closed(self) -> None:
        for pulls in ([_ran(25.0), _choked(22.0)], [_choked(22.0), _ran(25.0)]):
            held = _held(21.0, *pulls, anchor_clicks=25.0)
            self.assertEqual(held.grind_clicks, 23.0)

    def test_without_a_measured_shot_it_stays_where_the_coffee_ran(self) -> None:
        """Nothing measured says that finer would be better."""
        self.assertEqual(_held(21.0, _ran(24.0), _choked(22.0)).grind_clicks, 24.0)
        # But not all the way out to a setting far too coarse.
        self.assertEqual(_held(21.0, _ran(40.0), _choked(22.0)).grind_clicks, 25.0)

    def test_a_setting_that_ran_is_never_closed(self) -> None:
        coarse_dial = replace(K6, um_per_click=1.0, step_clicks=1.0)
        # One useful move is 10 clicks there, but 25 is known to run.
        self.assertEqual(
            _held(
                20.0, _ran(25.0), _choked(22.0), caps=coarse_dial, anchor_clicks=25.0
            ).grind_clicks,
            25.0,
        )

    def test_running_later_at_that_setting_or_finer_opens_it_again(self) -> None:
        for later in (22.0, 20.0):
            self.assertEqual(_held(21.0, _ran(later), _choked(22.0)).grind_clicks, 21.0)

    def test_having_run_there_before_does_not(self) -> None:
        """The newest evidence counts: a fresh bag can choke where the old ran."""
        self.assertEqual(_held(22.0, _choked(22.0), _ran(22.0)).grind_clicks, 25.0)

    def test_on_a_dial_that_runs_the_other_way(self) -> None:
        reverse = replace(K6, finer_direction="higher_is_finer")
        self.assertEqual(
            _held(60.0, _choked(60.0), caps=reverse).grind_clicks,
            57.0,
        )

    def test_the_end_of_the_dial_still_holds(self) -> None:
        self.assertEqual(_held(89.0, _choked(89.0)).grind_clicks, 90.0)
        reverse = replace(K6, finer_direction="higher_is_finer")
        self.assertEqual(_held(1.0, _choked(1.0), caps=reverse).grind_clicks, 0.0)

    def test_a_dial_with_tiny_clicks_moves_as_far_in_burr_distance(self) -> None:
        """An eighth of the K6's click: about eight times the clicks."""
        fine = replace(K6, um_per_click=2.0, max_clicks=720.0)
        held = _held(100.0, _choked(100.0), caps=fine)
        assert K6.um_per_click is not None and held.grind_clicks is not None
        self.assertAlmostEqual(
            (held.grind_clicks - 100.0) * 2.0, 3 * K6.um_per_click, delta=12.0
        )

    def test_rounding_never_lands_back_on_the_choked_setting(self) -> None:
        held = _held(20.0, _ran(22.4), _choked(22.0))
        self.assertEqual(held.grind_clicks, 23.0)

    def test_without_a_number_it_says_where_not_to_start(self) -> None:
        held = _held(None, _choked(22.0))
        self.assertIsNone(held.grind_clicks)
        self.assertTrue(any("coarser than 22" in note for note in held.notes))

    def test_a_correction_the_other_way_is_rewritten(self) -> None:
        note = "your last shot ran fast, go finer"
        held = _held(
            21.0,
            _choked(24.0),
            _ran(23.0),
            notes=(note,),
            grind_note=note,
            anchor_clicks=23.0,
        )
        self.assertEqual(held.grind_clicks, 27.0)
        self.assertNotIn(note, held.notes)
        self.assertTrue(any("go coarser, to 27" in n for n in held.notes))

    def test_a_return_to_a_choked_best_is_no_longer_called_one(self) -> None:
        note = "go back to 22: your best recipe for this coffee was at 22"
        held = _held(
            22.0,
            _choked(22.0),
            _ran(25.0),
            _ran(22.0),
            notes=("fresh", note),
            grind_note=note,
            anchor_clicks=25.0,
            step="return_to_best",
        )
        self.assertEqual(held.grind_clicks, 23.0)
        self.assertIsNone(held.step)
        self.assertNotIn(note, held.notes)
        self.assertIn("fresh", held.notes)


if __name__ == "__main__":
    unittest.main()
