"""The fit view must show the fit the recipe came from, not a lookalike.

A diagram of the engine's working is only worth having if it cannot disagree
with the engine. Every test here pins one number in the serialised payload to
the function that actually produced it, so a future change that recomputes
something in the view fails rather than quietly drawing a different line.

The fixture is the real dev history in miniature: a light coffee brewed at
94-96 C and a darker one at 91-92 C. That detail is not decoration -- it is the
reason the cross-bean pairing bug stayed invisible, because `temp_tolerance_c`
was already dropping every cross-bean pair for an unrelated reason.
"""

from __future__ import annotations

import unittest
from dataclasses import replace

from ai.rationale import Rationale
from core.api_schemas import FitOut
from core.brewing import (
    GrinderCaps,
    Recipe,
    ShotRecord,
    beta_prior,
    prep_comparable,
    target_for,
)
from core.calibration import fit_setup, theil_sen_terms
from core.engine import EngineResult, serialize_fit
from core.retrieval import shots_for_bean

# Unlike tests/_fixtures.K6, this dial runs 0-180 clicks.
K6 = GrinderCaps(
    min_clicks=0.0,
    max_clicks=180.0,
    step_clicks=1.0,
    um_per_click=16.0,
    finer_direction="lower_is_finer",
)
TARGET = target_for()
RWANDA, BRAZIL = 7, 8
NAMES = {RWANDA: "Gicumbi Red Bourbon", BRAZIL: "Cerrado"}


def _shot(bean_id: int, clicks: float, time_s: float, temp: float) -> ShotRecord:
    dose = 18.0 if bean_id == RWANDA else 16.0
    return ShotRecord(
        dose_g=dose,
        setup_id=1,
        bean_id=bean_id,
        grind_clicks=clicks,
        yield_g=dose * 2.0,
        time_s=time_s,
        brew_temp_c=temp,
        preinfusion_s=2.0,
        pause_s=2.0,
    )


# Each coffee internally consistent (lower click = finer = slower), the two
# brewed in temperature bands more than temp_tolerance_c apart.
HISTORY = [
    _shot(RWANDA, 26.0, 34.0, 94.0),
    _shot(RWANDA, 28.0, 30.0, 94.0),
    _shot(RWANDA, 30.0, 26.0, 94.0),
    _shot(BRAZIL, 35.0, 30.0, 91.0),
    _shot(BRAZIL, 36.0, 28.0, 91.0),
]


def _result(bean_id: int | None = RWANDA) -> EngineResult:
    """An EngineResult built the way recommend() builds one, minus the DB."""
    calibration = fit_setup(HISTORY, K6, beta_prior(K6), bean_id=bean_id)
    return EngineResult(
        recipe=Recipe(dose_g=18.0, grind_clicks=29.0),
        rationale=Rationale(headline="h", why="w", what_to_watch="x"),
        calibration=calibration,
        tier="A",
        llm_model=None,
        history=tuple(HISTORY),
        bean_history=tuple(shots_for_bean(HISTORY, bean_id)),
        target=TARGET,
        caps=K6,
    )


class TestThePictureIsDrawnAtOneDose(unittest.TestCase):
    """The Cerrado was brewed at 16 g and the recipe is for 18 g."""

    def test_points_are_carried_to_the_recipes_dose(self) -> None:
        payload = serialize_fit(_result(), NAMES, RWANDA)
        gamma = payload["law"]["gamma"]
        self.assertGreater(gamma, 0.0)
        self.assertEqual(payload["law"]["dose_ref_g"], 18.0)
        for shot in payload["shots"]:
            expected = shot["tr_measured"] * (18.0 / shot["dose_g"]) ** gamma
            self.assertAlmostEqual(shot["tr"], expected, places=2)

    def test_the_intercept_drawn_is_the_fitted_one_at_that_dose(self) -> None:
        result = _result()
        payload = serialize_fit(result, NAMES, RWANDA)
        law = payload["law"]
        self.assertEqual(law["alpha_reference_dose"], result.calibration.alpha)
        # The recipe is at the 18 g reference, so the two coincide here.
        self.assertAlmostEqual(law["alpha"], law["alpha_reference_dose"], places=9)

    def test_the_pairs_shown_used_the_gamma_beta_was_fitted_with(self) -> None:
        result = _result()
        shown = [p["slope"] for p in serialize_fit(result, NAMES, RWANDA)["pairs"]]
        fitted = [
            round(t.slope, 5)
            for t in theil_sen_terms(HISTORY, result.calibration.pair_gamma)
            if t.slope is not None
        ]
        self.assertTrue(shown)
        self.assertEqual(shown, fitted)


class TestThePictureMatchesTheEngine(unittest.TestCase):
    def test_the_shrinkage_terms_reconstruct_beta(self) -> None:
        """w*fitted + (1-w)*prior must land on the beta actually used."""
        law = serialize_fit(_result(), NAMES, RWANDA)["law"]
        w = law["shrink_weight"]
        rebuilt = w * law["beta_fitted"] + (1.0 - w) * law["beta_prior"]
        self.assertAlmostEqual(rebuilt, law["beta_used"], places=6)

    def test_pair_indices_point_at_shots_of_that_same_coffee(self) -> None:
        payload = serialize_fit(_result(), NAMES, RWANDA)
        shots = payload["shots"]
        for pair in payload["pairs"]:
            a, b = shots[pair["a_index"]], shots[pair["b_index"]]
            self.assertEqual(a["bean_id"], b["bean_id"])
            self.assertEqual(a["bean_id"], pair["bean_id"])

    def test_a_new_coffee_is_drawn_with_the_setups_floor(self) -> None:
        """The one it is held to while it has no shots of its own."""
        channeling = [
            _shot(RWANDA, clicks, time_s, 94.0)
            for clicks, time_s in ((26.0, 20.0), (28.0, 22.0), (30.0, 26.0))
        ]
        result = replace(
            _result(99),
            calibration=fit_setup(channeling, K6, beta_prior(K6), bean_id=99),
            history=tuple(channeling),
            bean_history=(),
        )
        self.assertEqual(serialize_fit(result, NAMES, 99)["floor"]["clicks"], 30.0)

    def test_the_rejected_cross_bean_pairs_are_reported(self) -> None:
        """Otherwise the exclusion is invisible.

        Every shot here still pairs with its own bag, so nothing reads as
        excluded in the shots themselves. The only way to see that the two
        coffees were kept apart is to count the pairs that never happened.
        """
        payload = serialize_fit(_result(), NAMES, RWANDA)
        self.assertTrue(all(s["used_in_fit"] for s in payload["shots"]))
        counts = payload["pairs_rejected_by_reason"]
        self.assertEqual(counts.get("a different coffee"), 6)  # 3 Rwanda x 2 Brazil
        for rejected in payload["pairs_rejected"]:
            self.assertNotEqual(rejected["bean_id"], rejected["other_bean_id"])

    def test_accepted_and_rejected_partition_the_candidates(self) -> None:
        """One decision per pair -- a pair is never in both lists or neither."""
        payload = serialize_fit(_result(), NAMES, RWANDA)
        accepted = {(p["a_index"], p["b_index"]) for p in payload["pairs"]}
        rejected = {(p["a_index"], p["b_index"]) for p in payload["pairs_rejected"]}
        self.assertEqual(accepted & rejected, set())
        shots = len(payload["shots"])
        every_pair = {(i, j) for i in range(shots) for j in range(i + 1, shots)}
        self.assertEqual({tuple(sorted(p)) for p in accepted | rejected}, every_pair)
        self.assertEqual(len(payload["pairs"]), len(accepted))
        self.assertEqual(len(payload["pairs_rejected"]), len(rejected))

    def test_every_shot_marked_used_really_fed_a_pair(self) -> None:
        payload = serialize_fit(_result(), NAMES, RWANDA)
        fed = {i for t in theil_sen_terms(HISTORY) for i in (t.a_index, t.b_index)}
        for shot in payload["shots"]:
            self.assertEqual(shot["used_in_fit"], shot["index"] in fed, shot)

    def test_an_excluded_shot_says_why_and_the_reason_holds(self) -> None:
        """A shot alone at its setting for its coffee cannot pair with anything."""
        lonely = _shot(BRAZIL, 41.0, 21.0, 88.0)
        history = [*HISTORY, lonely]
        calibration = fit_setup(history, K6, beta_prior(K6), bean_id=BRAZIL)
        result = EngineResult(
            recipe=Recipe(dose_g=16.0, grind_clicks=36.0),
            rationale=Rationale(headline="h", why="w", what_to_watch="x"),
            calibration=calibration,
            tier="A",
            llm_model=None,
            history=tuple(history),
            bean_history=tuple(shots_for_bean(history, BRAZIL)),
            target=TARGET,
            caps=K6,
        )
        payload = serialize_fit(result, NAMES, BRAZIL)
        FitOut.model_validate(payload)
        excluded = [s for s in payload["shots"] if not s["used_in_fit"]]
        self.assertTrue(excluded, "expected the 88 C shot to be excluded")
        for shot in excluded:
            self.assertTrue(shot["excluded_reason"])
        # And the stated reason is the real one: it is genuinely incomparable
        # with every other shot of its own coffee.
        same_bean = [s for s in history if s.bean_id == BRAZIL and s is not lonely]
        self.assertTrue(all(not prep_comparable(lonely, s) for s in same_bean))

    def test_the_offsets_shown_are_the_offsets_the_engine_fitted(self) -> None:
        result = _result()
        payload = serialize_fit(result, NAMES, RWANDA)
        for bean in payload["beans"]:
            self.assertAlmostEqual(
                bean["delta_bean"],
                result.calibration.bean_offsets[bean["id"]],
                places=4,
            )
        current = [b for b in payload["beans"] if b["is_current"]]
        self.assertEqual([b["id"] for b in current], [RWANDA])

    def test_the_floor_drawn_is_the_floor_that_clamps(self) -> None:
        """Same inputs apply_guardrails uses, so the same limit comes back."""
        from core.brewing import finest_useful_clicks

        result = _result()
        payload = serialize_fit(result, NAMES, RWANDA)
        expected = finest_useful_clicks(
            result.bean_history,
            K6,
            TARGET,
            result.calibration.beta,
            result.calibration.gamma,
        )
        self.assertEqual(payload["floor"]["clicks"], expected.hard_clicks)
        self.assertEqual(payload["floor"]["reason"], expected.hard_reason)
        if expected.clicks != expected.hard_clicks:
            self.assertEqual(payload["warning"]["clicks"], expected.clicks)
        else:
            self.assertIsNone(payload["warning"]["clicks"])


class TestWhyAShotWasLeftOut(unittest.TestCase):
    def _reasons(self, *history: ShotRecord) -> list[str | None]:
        result = replace(_result(), history=(*HISTORY, *history))
        shots = serialize_fit(result, NAMES, RWANDA)["shots"]
        return [s["excluded_reason"] for s in shots[len(HISTORY) :]]

    def test_the_reason_given_is_the_shots_own(self) -> None:
        third = 9  # a coffee the setup has not seen
        hot, cold = _shot(third, 30.0, 30.0, 96.0), _shot(third, 33.0, 26.0, 88.0)
        no_time = replace(hot, time_s=None)
        self.assertEqual(
            self._reasons(no_time), ["no grind setting or no time recorded"]
        )
        for reason in self._reasons(hot, cold):
            assert reason is not None
            self.assertIn("not comparable", reason)


class TestItStaysHonestWithNothingToShow(unittest.TestCase):
    def test_an_empty_history_serialises_without_inventing_a_law(self) -> None:
        calibration = fit_setup([], K6, beta_prior(K6))
        result = EngineResult(
            recipe=Recipe(dose_g=18.0),
            rationale=Rationale(headline="h", why="w", what_to_watch="x"),
            calibration=calibration,
            tier="D",
            llm_model=None,
            target=TARGET,
            caps=K6,
        )
        payload = serialize_fit(result, {}, None)
        FitOut.model_validate(payload)
        self.assertEqual(payload["shots"], [])
        self.assertEqual(payload["pairs"], [])
        self.assertEqual(payload["law"]["beta_source"], "prior")
        self.assertEqual(payload["law"]["shrink_weight"], 0.0)
        self.assertIsNone(payload["law"]["beta_fitted"])

    def test_two_settings_draw_no_fit_that_did_not_happen(self) -> None:
        """A comparable pair exists, but below the gate no median was taken."""
        history = HISTORY[:2]  # one coffee, two settings
        calibration = fit_setup(history, K6, beta_prior(K6), bean_id=RWANDA)
        self.assertEqual(calibration.beta_source, "prior")
        result = EngineResult(
            recipe=Recipe(dose_g=18.0, grind_clicks=28.0),
            rationale=Rationale(headline="h", why="w", what_to_watch="x"),
            calibration=calibration,
            tier="C",
            llm_model=None,
            history=tuple(history),
            bean_history=tuple(history),
            target=TARGET,
            caps=K6,
        )
        payload = serialize_fit(result, NAMES, RWANDA)
        self.assertEqual(payload["pairs"], [])
        for shot in payload["shots"]:
            self.assertFalse(shot["used_in_fit"])
            self.assertIn("textbook", shot["excluded_reason"])


if __name__ == "__main__":
    unittest.main()
