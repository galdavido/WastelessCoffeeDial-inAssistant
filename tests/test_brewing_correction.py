"""Closed-loop tests of the correction policy against the simulator.

These run in CI with no database and no network, which is the point: the
engine's behaviour is verifiable today, on a user with zero logged shots.

The two that matter most:
  * test_converges_into_the_band -- the loop actually dials a shot in.
  * test_never_goes_finer_in_the_channeling_regime -- it refuses the reflex
    ("ran long? grind finer") that the old prompt hardcoded and that
    docs/science.md#cameron shows makes things worse.
"""

from __future__ import annotations

import random
import unittest

from _fixtures import K6
from _fixtures import MACHINE_18G as FIXED_TEMP_MACHINE
from _sim import BedParams, simulate_shot
from core.brewing import (
    GrinderCaps,
    MachineCaps,
    Recipe,
    ShotRecord,
    TasteReading,
    apply_guardrails,
    beta_prior,
    correct,
    finest_useful_clicks,
    is_finer,
    normalised_time,
    shot_noise,
    target_for,
)
from core.calibration import fit_setup, theil_sen_comparable

PID_MACHINE = MachineCaps(
    basket_size_g=18.0, temp_min_c=88.0, temp_max_c=98.0, temp_controllable=True
)
TARGET = target_for()


def _pull(clicks: float, dose_g: float = 18.0) -> ShotRecord:
    """Pull a simulated shot and package it as a measured log row."""
    bed = BedParams(dose_g=dose_g)
    sim = simulate_shot(clicks, K6, bed, target_yield_g=dose_g * 2.0)
    return ShotRecord(
        dose_g=dose_g,
        grind_clicks=clicks,
        yield_g=dose_g * 2.0,
        time_s=sim.time_s,
        taste_axis=sim.taste_axis,
        astringent=sim.taste_axis in ("bitter", "very_bitter"),
        rating=4 if sim.taste_axis == "balanced" else 2,
    )


def _dialled_in(shot: ShotRecord) -> bool:
    """In the time band, or out of it but tasting right.

    The band is a taste convention (docs/science.md#ratio-espresso), so a
    balanced shot just outside it is a finished dial-in, not a miss.
    """
    tr = normalised_time(shot)
    assert tr is not None and TARGET.tr_lo is not None and TARGET.tr_hi is not None
    return TARGET.tr_lo <= tr <= TARGET.tr_hi or shot.taste_axis == "balanced"


class TestConvergence(unittest.TestCase):
    def _loop(self, start: float, max_iterations: int = 8) -> tuple[bool, float]:
        clicks = start
        beta = beta_prior(K6)
        for _ in range(max_iterations):
            shot = _pull(clicks)
            if _dialled_in(shot):
                return True, clicks
            recipe = correct(shot, TARGET, beta, K6, FIXED_TEMP_MACHINE)
            recipe = apply_guardrails(recipe, K6, FIXED_TEMP_MACHINE, [shot], TARGET)
            if recipe.grind_clicks is None or recipe.grind_clicks == clicks:
                break
            clicks = recipe.grind_clicks
        return _dialled_in(_pull(clicks)), clicks

    def test_converges_into_the_band(self) -> None:
        """From a spread of starting points, most runs land in target."""
        random.seed(20260905)
        starts = [random.uniform(31.0, 45.0) for _ in range(20)]
        landed = sum(1 for s in starts if self._loop(s)[0])
        self.assertGreaterEqual(
            landed,
            int(0.8 * len(starts)),
            f"only {landed}/{len(starts)} starting points converged",
        )

    def test_a_slow_shot_is_corrected_coarser(self) -> None:
        slow = _pull(31.0)  # runs long
        beta = beta_prior(K6)
        recipe = correct(slow, TARGET, beta, K6, FIXED_TEMP_MACHINE)
        assert recipe.grind_clicks is not None and slow.grind_clicks is not None
        self.assertTrue(is_finer(slow.grind_clicks, recipe.grind_clicks, K6))

    def test_a_fast_shot_is_corrected_finer(self) -> None:
        fast = _pull(42.0)  # gushes
        beta = beta_prior(K6)
        recipe = correct(fast, TARGET, beta, K6, FIXED_TEMP_MACHINE)
        assert recipe.grind_clicks is not None and fast.grind_clicks is not None
        self.assertTrue(is_finer(recipe.grind_clicks, fast.grind_clicks, K6))


class TestColdStart(unittest.TestCase):
    def test_starting_point_is_derived_not_the_hardware_midpoint(self) -> None:
        """The K6 spans 0-180 clicks; its midpoint is French press.

        300 um / 16 um-per-click ~= 19 clicks, which is a physical estimate
        and lands in the published espresso range.
        """
        from core.brewing import cold_start_clicks

        clicks = cold_start_clicks(K6)
        assert clicks is not None
        self.assertAlmostEqual(clicks, 19.0, delta=1.0)
        self.assertNotAlmostEqual(clicks, 90.0, delta=10.0)

    def test_unknown_micron_per_click_means_abstain(self) -> None:
        """No way to locate the dial, so no number -- tier E."""
        from core.brewing import cold_start_clicks

        unknown = GrinderCaps(min_clicks=0.0, max_clicks=180.0, step_clicks=1.0)
        self.assertIsNone(cold_start_clicks(unknown))


class TestCameronGuardrail(unittest.TestCase):
    def test_finer_but_faster_history_sets_a_floor(self) -> None:
        # 26 clicks is finer than 30 but runs faster: channeling.
        history = [_pull(30.0), _pull(26.0)]
        limit = finest_useful_clicks(history, K6, TARGET)
        self.assertIsNotNone(limit.clicks)
        self.assertIsNotNone(limit.reason)

    def test_never_goes_finer_in_the_channeling_regime(self) -> None:
        """The reflex the old prompt encoded, refused.

        A long shot that still tastes sour is bypassing the puck. Grinding
        finer there makes extraction worse, so the engine must not.
        """
        history = [_pull(30.0), _pull(26.0), _pull(24.0)]
        beta = beta_prior(K6)
        last = history[-1]
        recipe = correct(last, TARGET, beta, K6, FIXED_TEMP_MACHINE)
        guarded = apply_guardrails(recipe, K6, FIXED_TEMP_MACHINE, history, TARGET)
        assert guarded.grind_clicks is not None and last.grind_clicks is not None
        self.assertFalse(
            is_finer(guarded.grind_clicks, last.grind_clicks, K6),
            "engine tried to grind finer inside the channeling regime",
        )

    def test_one_sign_warns_but_does_not_stop_the_grinder(self) -> None:
        """A single shot carries clicks of noise (docs/science.md#channeling-detection)."""
        long_sour = ShotRecord(
            dose_g=18.0,
            grind_clicks=28.0,
            yield_g=36.0,
            time_s=45.0,
            taste_axis="sour",
        )
        limit = finest_useful_clicks([long_sour], K6, TARGET)
        self.assertEqual(limit.clicks, 28.0)
        self.assertIsNone(limit.hard_clicks)
        recipe = Recipe(dose_g=18.0, grind_clicks=25.0)
        guarded = apply_guardrails(recipe, K6, FIXED_TEMP_MACHINE, [long_sour], TARGET)
        self.assertEqual(guarded.grind_clicks, 25.0)
        self.assertIn("grind_channeling_warning", guarded.guardrails_hit)
        self.assertNotIn("grind_channeling_floor", guarded.guardrails_hit)

    def test_two_independent_signs_stop_the_grinder(self) -> None:
        def shot(clicks: float, taste: str, **kw: object) -> ShotRecord:
            return ShotRecord(
                dose_g=18.0,
                grind_clicks=clicks,
                yield_g=36.0,
                time_s=kw.pop("time_s", 45.0),  # type: ignore[arg-type]
                taste_axis=taste,  # type: ignore[arg-type]
                **kw,  # type: ignore[arg-type]
            )

        history = [
            shot(28.0, "sour"),  # long and sour
            shot(30.0, "sour", time_s=27.0, astringent=True),  # sour and drying
        ]
        limit = finest_useful_clicks(history, K6, TARGET)
        self.assertEqual(limit.hard_clicks, 30.0)
        recipe = Recipe(dose_g=18.0, grind_clicks=25.0)
        guarded = apply_guardrails(recipe, K6, FIXED_TEMP_MACHINE, history, TARGET)
        self.assertEqual(guarded.grind_clicks, 30.0)
        self.assertIn("grind_channeling_floor", guarded.guardrails_hit)
        self.assertEqual(limit.hard_kind, "channeling")

    def test_a_held_grind_is_not_told_to_go_finer(self) -> None:
        """The floor stops it at the last shot's setting: say so, not "finer"."""
        long_sour = ShotRecord(
            18.0,
            grind_clicks=28.0,
            yield_g=36.0,
            time_s=45.0,
            taste_axis="sour",
        )
        sour_drying = ShotRecord(
            18.0,
            grind_clicks=30.0,
            yield_g=36.0,
            time_s=27.0,
            taste_axis="sour",
            astringent=True,
        )
        fast = ShotRecord(18.0, grind_clicks=30.0, yield_g=36.0, time_s=18.0)
        history = [fast, long_sour, sour_drying]
        self.assertEqual(finest_useful_clicks(history, K6, TARGET).hard_clicks, 30.0)

        beta = beta_prior(K6)
        recipe = correct(fast, TARGET, beta, K6, FIXED_TEMP_MACHINE)
        assert recipe.grind_clicks is not None
        self.assertLess(recipe.grind_clicks, 30.0)
        self.assertIn("so go finer", recipe.grind_note or "")

        guarded = apply_guardrails(
            recipe, K6, FIXED_TEMP_MACHINE, history, TARGET, beta
        )
        self.assertEqual(guarded.grind_clicks, 30.0)
        self.assertFalse(any("so go finer" in note for note in guarded.notes))
        self.assertTrue(
            any(note.startswith("keep the grind at 30") for note in guarded.notes),
            guarded.notes,
        )
        # The field the explanation prompt sees moves with it.
        self.assertTrue((guarded.grind_note or "").startswith("keep the grind at 30"))

    def test_a_clamp_that_still_goes_finer_keeps_the_note(self) -> None:
        recipe = Recipe(
            dose_g=18.0,
            grind_clicks=20.0,
            notes=("your shot ran fast for the ratio, so go finer",),
            grind_note="your shot ran fast for the ratio, so go finer",
            anchor_clicks=30.0,
        )
        liked = ShotRecord(18.0, grind_clicks=30.0, yield_g=36.0, time_s=27.0, rating=5)
        guarded = apply_guardrails(recipe, K6, FIXED_TEMP_MACHINE, [liked], TARGET)
        self.assertEqual(guarded.grind_clicks, 28.0)
        self.assertIn(recipe.grind_note, guarded.notes)

    def test_the_leap_limit_is_not_called_channeling(self) -> None:
        """docs/science.md#channeling-detection: it is about guessing."""
        liked = ShotRecord(18.0, grind_clicks=30.0, yield_g=36.0, time_s=27.0, rating=5)
        limit = finest_useful_clicks([liked], K6, TARGET)
        self.assertEqual((limit.hard_clicks, limit.hard_kind), (28.0, "guess"))
        recipe = Recipe(dose_g=18.0, grind_clicks=24.0)
        guarded = apply_guardrails(recipe, K6, FIXED_TEMP_MACHINE, [liked], TARGET)
        self.assertEqual(guarded.grind_clicks, 28.0)
        self.assertIn("grind_finer_than_best", guarded.guardrails_hit)
        self.assertNotIn("grind_channeling_floor", guarded.guardrails_hit)

    def test_a_sour_shot_rated_well_does_not_set_the_leap_limit(self) -> None:
        shot = ShotRecord(
            18.0,
            grind_clicks=30.0,
            yield_g=36.0,
            time_s=27.0,
            rating=5,
            taste_axis="sour",
        )
        self.assertIsNone(finest_useful_clicks([shot], K6, TARGET).hard_clicks)

    def test_a_drying_shot_rated_well_does_not_set_the_leap_limit(self) -> None:
        shot = ShotRecord(
            18.0,
            grind_clicks=30.0,
            yield_g=36.0,
            time_s=27.0,
            rating=5,
            astringent=True,
        )
        self.assertIsNone(finest_useful_clicks([shot], K6, TARGET).hard_clicks)

    def test_pre_infusion_relief_does_not_loosen_the_leap_limit(self) -> None:
        """Pre-infusion mitigates channeling; it adds no evidence about grind."""
        liked = [
            ShotRecord(
                18.0,
                grind_clicks=30.0,
                yield_g=36.0,
                time_s=27.0,
                rating=5,
                preinfusion_s=6.0,
            )
            for _ in range(2)
        ]
        limit = finest_useful_clicks(liked, K6, TARGET)
        self.assertEqual((limit.hard_clicks, limit.hard_kind), (28.0, "guess"))

    def test_a_finer_step_inside_the_noise_is_not_a_sign(self) -> None:
        """2 clicks finer and a little faster: within one shot's scatter."""
        history = [
            ShotRecord(18.0, grind_clicks=30.0, yield_g=36.0, time_s=26.0),
            ShotRecord(18.0, grind_clicks=28.0, yield_g=36.0, time_s=24.0),
        ]
        limit = finest_useful_clicks(history, K6, TARGET, beta_prior(K6))
        self.assertIsNone(limit.clicks)

    def test_hardware_floor_is_respected(self) -> None:
        tight = GrinderCaps(
            min_clicks=30.0, max_clicks=40.0, step_clicks=1.0, um_per_click=16.0
        )
        recipe = Recipe(dose_g=18.0, grind_clicks=10.0)
        guarded = apply_guardrails(recipe, tight, FIXED_TEMP_MACHINE, [], TARGET)
        self.assertEqual(guarded.grind_clicks, 30.0)
        self.assertIn("grind_hardware_min", guarded.guardrails_hit)


class TestTastePolicy(unittest.TestCase):
    def _on_target_shot(self, **overrides: object) -> ShotRecord:
        base: dict[str, object] = {
            "dose_g": 18.0,
            "grind_clicks": 33.0,
            "yield_g": 36.0,
            "time_s": 28.0,
        }
        base.update(overrides)
        return ShotRecord(**base)  # type: ignore[arg-type]

    def _correct(self, **overrides: object) -> Recipe:
        shot = self._on_target_shot(**overrides)
        return correct(shot, TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE)

    def test_a_no_taste_shot_rated_low_holds_and_asks_for_the_taste(self) -> None:
        r = self._correct(rating=2)
        self.assertEqual((r.grind_clicks, r.yield_g), (33.0, 36.0))
        self.assertFalse(any("on target" in n for n in r.notes))
        self.assertTrue(any("sour or bitter" in n for n in r.notes))

    def test_a_no_taste_unrated_shot_is_not_called_on_target(self) -> None:
        r = self._correct()
        self.assertEqual(r.grind_clicks, 33.0)
        self.assertFalse(any("on target" in n for n in r.notes))

    def test_a_no_taste_shot_rated_well_is_on_target(self) -> None:
        r = self._correct(rating=4)
        self.assertTrue(any("on target" in n for n in r.notes))

    def test_drying_with_no_taste_goes_one_step_coarser(self) -> None:
        r = self._correct(astringent=True, rating=5)
        assert r.grind_clicks is not None
        self.assertTrue(is_finer(33.0, r.grind_clicks, K6), "expected coarser")
        self.assertEqual(abs(r.grind_clicks - 33.0), K6.step_clicks)

    def test_a_no_taste_shot_rated_three_holds(self) -> None:
        r = self._correct(rating=3)
        self.assertEqual((r.grind_clicks, r.yield_g), (33.0, 36.0))
        self.assertFalse(any("on target" in n for n in r.notes))

    def test_a_balanced_but_drying_shot_in_band_goes_one_step_coarser(self) -> None:
        r = self._correct(taste_axis="balanced", astringent=True)
        assert r.grind_clicks is not None
        self.assertTrue(is_finer(33.0, r.grind_clicks, K6), "expected coarser")
        self.assertEqual(abs(r.grind_clicks - 33.0), K6.step_clicks)
        self.assertFalse(any("on target" in n for n in r.notes))

    def test_a_balanced_shot_that_is_not_drying_is_on_target(self) -> None:
        r = self._correct(taste_axis="balanced", astringent=False)
        self.assertEqual(r.grind_clicks, 33.0)
        self.assertTrue(any("on target" in n for n in r.notes))

    def test_a_fast_no_taste_shot_rated_low_is_still_corrected(self) -> None:
        r = self._correct(time_s=17.0, rating=2)
        assert r.grind_clicks is not None
        self.assertTrue(is_finer(r.grind_clicks, 33.0, K6))

    def test_bitter_without_astringency_does_not_touch_the_grind(self) -> None:
        """The most common false correction in dial-in advice."""
        shot = self._on_target_shot(taste_axis="bitter", astringent=False)
        recipe = correct(shot, TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE)
        self.assertEqual(recipe.grind_clicks, shot.grind_clicks)
        assert recipe.yield_g is not None
        self.assertLess(recipe.yield_g, 36.0, "expected a shorter ratio instead")

    def test_bitter_and_astringent_goes_coarser_before_touching_temperature(
        self,
    ) -> None:
        """Grind before temperature, even on a PID machine: temperature alone
        barely moves extraction (docs/science.md#temp-by-roast)."""
        shot = self._on_target_shot(
            taste_axis="bitter", astringent=True, brew_temp_c=94.0
        )
        recipe = correct(shot, TARGET, beta_prior(K6), K6, PID_MACHINE)
        assert recipe.grind_clicks is not None
        self.assertFalse(is_finer(recipe.grind_clicks, 33.0, K6))
        self.assertNotEqual(recipe.grind_clicks, 33.0)
        self.assertEqual(recipe.brew_temp_c, 94.0)

    def test_bitter_and_astringent_without_a_grind_shortens_the_ratio(self) -> None:
        shot = self._on_target_shot(
            taste_axis="bitter", astringent=True, grind_clicks=None
        )
        recipe = correct(shot, TARGET, beta_prior(K6), K6, PID_MACHINE)
        assert recipe.yield_g is not None
        self.assertLess(recipe.yield_g, 36.0)

    def test_sour_on_a_pid_machine_lengthens_the_ratio_before_heating(self) -> None:
        shot = self._on_target_shot(taste_axis="sour", brew_temp_c=93.0)
        recipe = correct(shot, TARGET, beta_prior(K6), K6, PID_MACHINE)
        assert recipe.yield_g is not None
        self.assertGreater(recipe.yield_g, 36.0)
        self.assertEqual(recipe.brew_temp_c, 93.0)

    def test_sour_at_the_long_end_of_the_ratio_raises_the_temperature(self) -> None:
        shot = self._on_target_shot(
            taste_axis="sour", yield_g=45.0, time_s=35.0, brew_temp_c=93.0
        )
        recipe = correct(shot, TARGET, beta_prior(K6), K6, PID_MACHINE)
        self.assertEqual(recipe.brew_temp_c, 94.0)

    def test_sour_at_the_long_end_without_a_pid_goes_one_step_finer(self) -> None:
        shot = self._on_target_shot(taste_axis="sour", yield_g=45.0, time_s=35.0)
        recipe = correct(shot, TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE)
        assert recipe.grind_clicks is not None
        self.assertTrue(is_finer(recipe.grind_clicks, 33.0, K6))

    def test_a_fast_shot_that_tasted_balanced_keeps_its_grind(self) -> None:
        """The time band is a convention; the cup is the target."""
        shot = self._on_target_shot(time_s=17.0, taste_axis="balanced")
        recipe = correct(shot, TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE)
        self.assertEqual(recipe.grind_clicks, 33.0)
        self.assertEqual(recipe.target_time_s, 17)
        # Its own time is the target, so the band collapses to that point.
        self.assertEqual(recipe.target_time_lo_s, 17)

    def test_a_fast_shot_rated_well_with_no_taste_keeps_its_grind(self) -> None:
        shot = self._on_target_shot(time_s=17.0, rating=4)
        recipe = correct(shot, TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE)
        self.assertEqual(recipe.grind_clicks, 33.0)

    def test_a_fast_balanced_but_drying_shot_is_still_corrected(self) -> None:
        shot = self._on_target_shot(time_s=17.0, taste_axis="balanced", astringent=True)
        recipe = correct(shot, TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE)
        assert recipe.grind_clicks is not None
        self.assertTrue(is_finer(recipe.grind_clicks, 33.0, K6))

    def test_a_fast_sour_shot_is_still_corrected_finer(self) -> None:
        shot = self._on_target_shot(time_s=17.0, taste_axis="sour")
        recipe = correct(shot, TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE)
        assert recipe.grind_clicks is not None
        self.assertTrue(is_finer(recipe.grind_clicks, 33.0, K6))

    def test_sour_on_a_fixed_temp_machine_lengthens_the_ratio(self) -> None:
        shot = self._on_target_shot(taste_axis="sour")
        recipe = correct(shot, TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE)
        assert recipe.yield_g is not None
        self.assertGreater(recipe.yield_g, 36.0)
        self.assertIsNone(recipe.brew_temp_c)

    def test_fixed_temp_machines_never_get_temperature_advice(self) -> None:
        recipe = Recipe(dose_g=18.0, brew_temp_c=93.0)
        guarded = apply_guardrails(recipe, K6, FIXED_TEMP_MACHINE, [], TARGET)
        self.assertIsNone(guarded.brew_temp_c)
        self.assertIn("temp_not_controllable", guarded.guardrails_hit)


class TestTasteVerdict(unittest.TestCase):
    """docs/science.md#taste-noise: the recipe's tastings decide, not the last."""

    def _correct(
        self,
        taste: TasteReading | None,
        machine: MachineCaps = FIXED_TEMP_MACHINE,
        **overrides: object,
    ) -> Recipe:
        base: dict[str, object] = {
            "dose_g": 18.0,
            "grind_clicks": 33.0,
            "yield_g": 36.0,
            "time_s": 28.0,
        }
        base.update(overrides)
        shot = ShotRecord(**base)  # type: ignore[arg-type]
        return correct(shot, TARGET, beta_prior(K6), K6, machine, taste=taste)

    def test_unclear_in_the_band_repeats_the_real_recipe(self) -> None:
        r = self._correct(
            TasteReading("unclear", tastings=1),
            taste_axis="sour",
            yield_g=41.4,
            time_s=31.0,
        )
        self.assertEqual((r.grind_clicks, r.yield_g), (33.0, 41.4))
        self.assertIn("again", r.grind_note or "")

    def test_unclear_out_of_the_band_leaves_it_to_the_clock(self) -> None:
        r = self._correct(
            TasteReading("unclear", tastings=2), time_s=17.0, taste_axis="balanced"
        )
        assert r.grind_clicks is not None
        self.assertTrue(is_finer(r.grind_clicks, 33.0, K6))

    def test_promising_is_repeated_and_not_yet_called_on_target(self) -> None:
        r = self._correct(TasteReading("promising", tastings=1), taste_axis="balanced")
        self.assertEqual(r.grind_clicks, 33.0)
        self.assertIn("promising", r.grind_note or "")
        self.assertFalse(any("on target" in n for n in r.notes))

    def test_promising_out_of_the_band_keeps_its_own_time(self) -> None:
        r = self._correct(
            TasteReading("promising", tastings=1), time_s=17.0, taste_axis="balanced"
        )
        self.assertEqual((r.grind_clicks, r.target_time_s), (33.0, 17))

    def test_one_sour_cup_does_not_undo_a_confirmed_recipe(self) -> None:
        r = self._correct(TasteReading("confirmed", tastings=4), taste_axis="sour")
        self.assertEqual((r.grind_clicks, r.yield_g), (33.0, 36.0))

    def test_the_recipes_verdict_outranks_the_last_cup(self) -> None:
        r = self._correct(
            TasteReading("off", side=-1, tastings=3, agreeing=2), taste_axis="balanced"
        )
        assert r.yield_g is not None
        self.assertGreater(r.yield_g, 36.0)
        self.assertTrue(any("twice" in n for n in r.notes))

    def test_drying_picks_the_grind_and_plain_bitter_the_yield(self) -> None:
        drying = self._correct(TasteReading("off", side=1, drying=True, agreeing=2))
        self.assertEqual(drying.grind_clicks, 34.0)
        plain = self._correct(TasteReading("off", side=1, agreeing=2))
        assert plain.yield_g is not None
        self.assertEqual(plain.grind_clicks, 33.0)
        self.assertLess(plain.yield_g, 36.0)

    def test_a_good_cup_at_a_longer_ratio_keeps_it(self) -> None:
        r = self._correct(None, taste_axis="balanced", yield_g=41.4, time_s=31.0)
        self.assertEqual(r.yield_g, 41.4)

    def test_a_repeat_inside_the_time_noise_keeps_the_yield(self) -> None:
        shot = ShotRecord(18.0, grind_clicks=33.0, yield_g=41.4, time_s=27.8)
        r = correct(shot, TARGET, beta_prior(K6), K6, FIXED_TEMP_MACHINE, noise_ln=0.12)
        self.assertIn("again", r.grind_note or "")
        self.assertEqual((r.grind_clicks, r.yield_g), (33.0, 41.4))

    def test_a_repeat_keeps_a_temperature_outside_the_roasts_band(self) -> None:
        r = self._correct(
            TasteReading("unclear", tastings=1), PID_MACHINE, brew_temp_c=96.0
        )
        self.assertEqual(r.brew_temp_c, 96.0)

    def test_a_recipe_already_at_the_long_end_moves_the_temperature(self) -> None:
        r = self._correct(
            TasteReading("off", side=-1, agreeing=2),
            PID_MACHINE,
            yield_g=40.0,
            time_s=31.0,
            brew_temp_c=93.0,
        )
        self.assertEqual(r.brew_temp_c, 94.0)


class TestDeadband(unittest.TestCase):
    """docs/science.md#deadband: no new click number for a gap one shot
    cannot resolve."""

    def _shot(self, time_s: float, clicks: float = 33.0) -> ShotRecord:
        return ShotRecord(
            dose_g=18.0,
            grind_clicks=clicks,
            yield_g=36.0,
            time_s=time_s,
            taste_axis="sour",
        )

    def test_a_near_miss_says_pull_it_again(self) -> None:
        last = self._shot(32.0)  # just over the 30 s top of the band
        recipe = correct(
            last,
            TARGET,
            beta_prior(K6),
            K6,
            FIXED_TEMP_MACHINE,
            noise_ln=shot_noise([last])[0],
        )
        self.assertEqual(recipe.grind_clicks, 33.0)
        self.assertTrue(any("pull the same shot again" in n for n in recipe.notes))

    def test_a_clear_miss_still_moves_the_grind(self) -> None:
        last = self._shot(45.0)
        recipe = correct(
            last,
            TARGET,
            beta_prior(K6),
            K6,
            FIXED_TEMP_MACHINE,
            noise_ln=shot_noise([last])[0],
        )
        self.assertNotEqual(recipe.grind_clicks, 33.0)

    def test_replicates_narrow_the_deadband(self) -> None:
        """Three shots agreeing at 33 s are evidence one shot is not."""
        alone = correct(
            self._shot(33.0),
            TARGET,
            beta_prior(K6),
            K6,
            FIXED_TEMP_MACHINE,
            noise_ln=0.12,
        )
        self.assertEqual(alone.grind_clicks, 33.0)
        shots = [self._shot(33.0), self._shot(33.5), self._shot(32.5)]
        recipe = correct(
            shots[0],
            TARGET,
            beta_prior(K6),
            K6,
            FIXED_TEMP_MACHINE,
            noise_ln=0.12,
            replicates=shots,
        )
        self.assertNotEqual(recipe.grind_clicks, 33.0)

    def test_noise_falls_back_to_the_prior_without_replicates(self) -> None:
        sigma, df = shot_noise([self._shot(30.0), self._shot(28.0, clicks=31.0)])
        self.assertEqual(df, 0)
        self.assertAlmostEqual(sigma, 0.12)

    def test_noise_is_measured_from_repeat_shots(self) -> None:
        wide = [self._shot(20.0), self._shot(40.0), self._shot(30.0)]
        sigma, df = shot_noise(wide)
        self.assertEqual(df, 2)
        self.assertGreater(sigma, 0.12)


class TestFreshCoffee(unittest.TestCase):
    """docs/science.md#fresh-band: twice the band, half the move."""

    def _grind(self, time_s: float, days: int) -> float:
        """What comes after 33 clicks, at the target's own ratio."""
        last = ShotRecord(18.0, grind_clicks=33.0, yield_g=36.0, time_s=time_s)
        recipe = correct(
            last,
            TARGET,
            beta_prior(K6),
            K6,
            FIXED_TEMP_MACHINE,
            days_since_roast=days,
        )
        assert recipe.grind_clicks is not None
        return recipe.grind_clicks

    def test_a_shot_just_outside_the_band_does_not_move_the_grind(self) -> None:
        for time_s in (22.8, 32.2):  # the band is 25 to 30 s
            self.assertNotEqual(self._grind(time_s, days=20), 33.0, time_s)
            self.assertEqual(self._grind(time_s, days=3), 33.0, time_s)

    def test_one_far_outside_moves_it_by_less(self) -> None:
        self.assertGreater(self._grind(50.0, days=3), 33.0)
        self.assertLess(self._grind(50.0, days=3), self._grind(50.0, days=20))


class TestGuardrailInvariants(unittest.TestCase):
    def test_output_never_escapes_hardware_bounds(self) -> None:
        random.seed(7)
        for _ in range(200):
            recipe = Recipe(
                dose_g=random.uniform(5.0, 40.0),
                grind_clicks=random.uniform(-50.0, 150.0),
                yield_g=random.uniform(0.0, 200.0),
                brew_temp_c=random.uniform(60.0, 120.0),
            )
            guarded = apply_guardrails(recipe, K6, PID_MACHINE, [], TARGET)
            assert guarded.grind_clicks is not None
            self.assertGreaterEqual(guarded.grind_clicks, 0.0)
            self.assertLessEqual(guarded.grind_clicks, 90.0)
            self.assertGreaterEqual(guarded.dose_g, 18.0 * 0.75)
            self.assertLessEqual(guarded.dose_g, 18.0 * 1.05)
            assert guarded.brew_temp_c is not None
            self.assertGreaterEqual(guarded.brew_temp_c, 88.0)
            self.assertLessEqual(guarded.brew_temp_c, 98.0)

    def test_a_beverage_lighter_than_the_dose_is_pulled_back_into_band(self) -> None:
        # 9 g out of an 18 g dose is a 1:0.5 ratio -- physically possible but
        # far outside any espresso band, so it gets clamped to the band edge
        # rather than passed through.
        recipe = Recipe(dose_g=18.0, yield_g=9.0)
        guarded = apply_guardrails(recipe, K6, PID_MACHINE, [], TARGET)
        self.assertIn("ratio_out_of_band", guarded.guardrails_hit)
        assert guarded.yield_g is not None
        self.assertGreater(guarded.yield_g, guarded.dose_g)
        self.assertAlmostEqual(
            guarded.yield_g / guarded.dose_g, TARGET.ratio_lo, places=2
        )

    def test_numeric_tokens_cover_every_recommended_number(self) -> None:
        recipe = Recipe(
            dose_g=18.0,
            grind_clicks=33.0,
            yield_g=36.0,
            target_time_s=28.0,
        )
        tokens = recipe.numeric_tokens()
        for expected in ("18", "33", "36", "28"):
            self.assertIn(expected, tokens)


class TestCalibration(unittest.TestCase):
    def test_no_data_means_pure_prior(self) -> None:
        """The default path for a user who has logged nothing."""
        fit = fit_setup([], K6, beta_prior(K6))
        self.assertEqual(fit.beta_source, "prior")
        self.assertEqual(fit.confidence, 0.0)
        self.assertEqual(fit.beta, beta_prior(K6))

    def test_repeat_shots_at_one_setting_do_not_build_confidence(self) -> None:
        shots = [_pull(33.0) for _ in range(10)]
        fit = fit_setup(shots, K6, beta_prior(K6))
        self.assertEqual(fit.n_eff, 1)
        self.assertEqual(fit.beta_source, "prior")

    def test_theil_sen_recovers_the_simulator_slope(self) -> None:
        shots = [_pull(float(c)) for c in (31, 33, 35, 37, 39, 41, 43, 45)]
        fit = fit_setup(shots, K6, beta_prior(K6))
        self.assertEqual(fit.beta_source, "shrunk")
        assert fit.beta is not None
        # Slope must at least have the right sign and sane magnitude.
        self.assertLess(fit.beta, 0.0)
        self.assertLess(abs(fit.beta), 0.5)

    def test_theil_sen_tolerates_one_bad_measurement(self) -> None:
        clean = [
            ShotRecord(
                dose_g=18.0,
                grind_clicks=float(c),
                yield_g=36.0,
                time_s=60.0 * 2.718281828 ** (-0.1 * c),
            )
            for c in range(30, 40)
        ]
        slope_clean = theil_sen_comparable(clean)
        # A mis-logged shot: the timer left running.
        bad = ShotRecord(
            dose_g=18.0,
            grind_clicks=35.0,
            yield_g=36.0,
            time_s=900.0,
        )
        slope_corrupted = theil_sen_comparable([*clean, bad])
        assert slope_clean is not None and slope_corrupted is not None
        self.assertAlmostEqual(slope_clean, slope_corrupted, places=2)


class TestDose(unittest.TestCase):
    """The dose the user asks for is the dose the recipe is for."""

    SHOT = ShotRecord(
        dose_g=18.0,
        grind_clicks=30.0,
        yield_g=36.0,
        time_s=27.0,
        taste_axis="balanced",
    )
    NO_BASKET = MachineCaps(basket_size_g=None, temp_controllable=False)

    def test_without_a_request_the_coffee_keeps_its_own_dose(self) -> None:
        recipe = correct(self.SHOT, TARGET, beta_prior(K6), K6, PID_MACHINE)
        self.assertEqual(recipe.dose_g, 18.0)
        self.assertEqual(recipe.yield_g, 36.0)

    def test_a_requested_dose_is_honoured_and_the_ratio_kept(self) -> None:
        """Regression: the dose field was ignored once a coffee had a shot."""
        recipe = correct(
            self.SHOT,
            TARGET,
            beta_prior(K6),
            K6,
            self.NO_BASKET,
            dose_g=20.0,
        )
        self.assertEqual(recipe.dose_g, 20.0)
        self.assertEqual(recipe.yield_g, 40.0)
        self.assertTrue(
            any("changed the dose" in note for note in recipe.notes),
            "the grind is still solved at the old dose, and the user must be told",
        )

    def test_espresso_without_a_basket_is_held_to_a_plausible_dose(self) -> None:
        recipe = Recipe(dose_g=30.0, yield_g=60.0)
        guarded = apply_guardrails(recipe, K6, self.NO_BASKET, [], TARGET)
        self.assertEqual(guarded.dose_g, 22.0)
        self.assertIn("dose_plausible_range", guarded.guardrails_hit)
        assert guarded.yield_g is not None
        self.assertAlmostEqual(guarded.yield_g / guarded.dose_g, 2.0, places=2)


if __name__ == "__main__":
    unittest.main()
