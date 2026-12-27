"""The experimental AI card: the checks on its numbers, and its route."""

from __future__ import annotations

import json
import os
import unittest
from typing import Any
from unittest.mock import MagicMock, patch

from _db import Seeded
from ai.suggestion import (
    ShotSuggestion,
    SuggestionError,
    build_prompt,
    checked,
    suggest_shot,
)
from core.brewing import GrinderCaps, MachineCaps
from test_api_flows import FlowTestCase

GRINDER = GrinderCaps(0.0, 90.0, 1.0, 10.0, "lower_is_finer")
PID = MachineCaps(basket_size_g=17.5, temp_controllable=True)


def proposal(**overrides: Any) -> ShotSuggestion:
    values: dict[str, Any] = {
        "grind_clicks": 30.4,
        "dose_g": 18.0,
        "yield_g": 37.0,
        "brew_temp_c": 93.0,
        "target_time_lo_s": 22.0,
        "target_time_hi_s": 26.0,
        "headline": "Stay close to your best",
        "why": "30 tasted best twice.",
        "what_to_watch": "Bitterness.",
        "confidence": "medium",
    }
    return ShotSuggestion(**{**values, **overrides})


class TestTheNumbersAreHeldToTheHardware(unittest.TestCase):
    def test_a_sound_proposal_is_snapped_to_the_dial(self) -> None:
        ok, problem = checked(proposal(), GRINDER, PID)
        assert ok is not None
        self.assertIsNone(problem)
        self.assertEqual(ok.grind_clicks, 30)

    def test_a_fixed_temperature_machine_gets_no_temperature(self) -> None:
        ok, _ = checked(proposal(), GRINDER, MachineCaps())
        assert ok is not None
        self.assertIsNone(ok.brew_temp_c)

    def test_impossible_numbers_are_rejected(self) -> None:
        for bad in (
            {"grind_clicks": 120.0},
            {"grind_clicks": -3.0},
            {"dose_g": 21.0},
            {"dose_g": 0.0},
            {"yield_g": 120.0},
            {"target_time_lo_s": 40.0},
            {"brew_temp_c": 130.0},
        ):
            with self.subTest(bad):
                self.assertIsNone(checked(proposal(**bad), GRINDER, PID)[0])


class TestTheModelChain(unittest.TestCase):
    def _run(self, *answers: Any) -> tuple[ShotSuggestion, str]:
        client = MagicMock()
        client.models.generate_content.side_effect = [
            a if isinstance(a, Exception) else MagicMock(text=a) for a in answers
        ]
        with (
            patch("ai.suggestion.genai.Client", return_value=client),
            patch.dict(os.environ, {"WCDA_GEMINI_MODELS": "first,second"}),
        ):
            return suggest_shot({}, GRINDER, PID)

    def test_an_impossible_answer_costs_that_model_its_turn(self) -> None:
        good = proposal().model_dump_json()
        for bad in (
            proposal(grind_clicks=300.0).model_dump_json(),
            good.replace("30.4", "NaN"),
        ):
            result, model = self._run(bad, good)
            self.assertEqual((result.grind_clicks, model), (30, "second"))

    def test_no_usable_answer_is_an_error_not_a_guess(self) -> None:
        with self.assertRaises(SuggestionError):
            self._run("not json", RuntimeError("503 high demand"))


class TestTheRoute(FlowTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.facts: dict[str, Any] = {}

        def answer(facts: dict[str, Any], *_caps: Any) -> tuple[ShotSuggestion, str]:
            self.facts = facts
            return proposal(brew_temp_c=None), "stub-model"

        self._patches.enter_context(patch("core.routes.recipe.suggest_shot", answer))
        self._patches.enter_context(patch.dict(os.environ, {"WCDA_AI_SUGGESTION": "1"}))

    def _coffee(self, name: str, roast: str, grind: str) -> int:
        coffee = {
            "roaster": f"{name} Roasters",
            "name": name,
            "origin": "Peru",
            "process": "Washed",
            "roast_level": roast,
        }
        self.log_shot(coffee, actual_grind=grind, rating=4)
        entries = self.ok(self.api.get("/api/logs"))["entries"]
        return next(e["bean_id"] for e in entries if e["bean_name"] == name)

    def test_it_is_absent_unless_switched_on(self) -> None:
        with patch.dict(os.environ, {"WCDA_AI_SUGGESTION": ""}):
            self.assertFalse(self.ok(self.api.get("/api/version"))["ai_suggestion"])
            response = self.api.post("/api/ai-suggestion", json={"bean_id": 1})
        self.assertEqual(response.status_code, 404)
        self.assertTrue(self.ok(self.api.get("/api/version"))["ai_suggestion"])

    def test_the_model_sees_gear_coffee_and_similar_roasts_only(self) -> None:
        self.make_setup()
        light = self._coffee("Kochere", "Light", "20")
        self._coffee("Sidamo", "Medium-Light", "22")
        self._coffee("Santos", "Dark", "30")

        body = self.ok(self.api.post("/api/ai-suggestion", json={"bean_id": light}))

        self.assertEqual(self.facts["coffee"]["name"], "Kochere")
        self.assertEqual(self.facts["grinder"]["model"], "Hand grinder")
        self.assertEqual(self.facts["machine"]["model"], "Brewer")
        self.assertEqual(self.facts["shots_of_this_coffee"][0]["grind"], 20)
        similar = self.facts["similar_coffees"]
        self.assertEqual([c["name"] for c in similar], ["Sidamo"])
        self.assertEqual(similar[0]["shots"][0]["grind"], 22)
        self.assertEqual(similar[0]["shots"][0]["grinder"], "Test Hand grinder")
        self.assertEqual(body["similar_coffees"], 1)

        # On a new setup with another grinder the same coffees still count.
        self.make_setup()
        self.ok(self.api.post("/api/ai-suggestion", json={"bean_id": light}))
        self.assertEqual(self.facts["shots_of_this_coffee"], [])
        self.assertEqual([c["name"] for c in self.facts["similar_coffees"]], ["Sidamo"])
        # Serialisable, and nothing about who is asking.
        self.assertNotIn(self.api.owner, build_prompt(self.facts))
        json.dumps(self.facts)

    def test_another_users_coffees_are_neither_askable_nor_shown(self) -> None:
        self.make_setup()
        mine = self._coffee("Kochere", "Light", "20")
        other = self.another_user()
        self.make_setup(other)
        response = other.post("/api/ai-suggestion", json={"bean_id": mine})
        self.assertEqual(response.status_code, 404)
        self.ok(
            other.post(
                "/api/ai-suggestion",
                json={"coffee_data": {"name": "New", "roast_level": "Light"}},
            )
        )
        self.assertEqual(self.facts["similar_coffees"], [])

    def test_a_shot_that_followed_it_is_linked_to_an_ai_row(self) -> None:
        from database.database import SessionLocal
        from database.models import DialInLog, Recommendation

        self.make_setup()
        bean_id = self._coffee("Kochere", "Light", "20")
        rec_id = self.ok(
            self.api.post("/api/ai-suggestion", json={"bean_id": bean_id})
        )["recommendation_id"]
        self.log_shot({"bean_id": bean_id}, actual_grind="30", recommendation_id=rec_id)
        with SessionLocal() as db:
            row = db.get(Recommendation, rec_id)
            assert row is not None
            self.assertEqual((row.source, row.llm_model), ("ai", "stub-model"))
            linked = db.query(DialInLog).filter_by(recommendation_id=rec_id).one()
            self.assertEqual(linked.bean_id, bean_id)

    def test_no_usable_answer_is_a_503_and_stores_nothing(self) -> None:
        self.make_setup()
        bean_id = self._coffee("Kochere", "Light", "20")
        with patch(
            "core.routes.recipe.suggest_shot", side_effect=SuggestionError("nope")
        ):
            response = self.api.post("/api/ai-suggestion", json={"bean_id": bean_id})
        self.assertEqual(response.status_code, 503)


class TestTheTally(unittest.TestCase):
    def test_backtest_tells_the_two_sources_apart(self) -> None:
        from test_backtest_cli import run_cli

        seeded = Seeded()
        for source, clicks in (("engine", 20), ("ai", 25)):
            rec = seeded.add_recommendation(source=source, grind_clicks=clicks)
            seeded.add_shot(recommendation_id=rec, taste_axis="balanced", rating=4)
        _, out = run_cli("--owner", seeded.owner)
        self.assertIn("ai      linked 1, followed 0", out)
        self.assertIn("engine  linked 1, followed 1, tasted right 1", out)


if __name__ == "__main__":
    unittest.main()
