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

    def test_the_limits_are_those_of_this_gear(self) -> None:
        grinder = GrinderCaps(10.0, 40.0, 1.0, 10.0, "lower_is_finer")
        machine = MachineCaps(17.5, 90.0, 94.0, temp_controllable=True)
        for ok, numbers in (
            (True, {"grind_clicks": 10.0}),
            (False, {"grind_clicks": 9.0}),
            (True, {"grind_clicks": 40.0}),
            (False, {"grind_clicks": 41.0}),
            (True, {"brew_temp_c": 94.0}),
            (False, {"brew_temp_c": 95.0}),
            (False, {"brew_temp_c": 89.0}),
        ):
            with self.subTest(numbers):
                result, _ = checked(proposal(**numbers), grinder, machine)
                self.assertEqual(result is not None, ok)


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
        self._patches.enter_context(patch("core.ai_facts.suggest_shot", answer))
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
        self.make_setup()
        # A coffee of their own: otherwise it is a 404 for another reason.
        bean_id = self._coffee("Mine", "Light", "20")
        with patch.dict(os.environ, {"WCDA_AI_SUGGESTION": ""}):
            self.assertFalse(self.ok(self.api.get("/api/version"))["ai_suggestion"])
            response = self.api.post("/api/ai-suggestion", json={"bean_id": bean_id})
        self.assertEqual(response.status_code, 404)
        self.assertTrue(self.ok(self.api.get("/api/version"))["ai_suggestion"])

    def test_the_model_sees_gear_coffee_and_similar_roasts_only(self) -> None:
        gear = self.make_setup()
        light = self._coffee("Kochere", "Light", "20")
        similar_id = self._coffee("Sidamo", "Medium-Light", "22")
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
        # A step lighter is as near as a step darker.
        self.ok(
            self.api.post("/api/ai-suggestion", json={"bean_id": similar_id}),
        )
        self.assertEqual(
            [c["name"] for c in self.facts["similar_coffees"]], ["Kochere"]
        )

        # On another grinder the same coffees still count.
        other = {"type": "grinder", "brand": "Test", "model": "Other grinder"}
        added = self.ok(self.api.post("/api/equipment/library", json=other))
        self.choose(added["equipment"], gear["machine"])
        self.ok(self.api.post("/api/ai-suggestion", json={"bean_id": light}))
        self.assertEqual(self.facts["shots_of_this_coffee"], [])
        self.assertEqual([c["name"] for c in self.facts["similar_coffees"]], ["Sidamo"])
        # Serialisable, and nothing about who is asking.
        self.assertNotIn(self.api.owner, build_prompt(self.facts))
        json.dumps(self.facts)

    def test_it_needs_a_coffee_to_ask_about(self) -> None:
        self.make_setup()
        response = self.api.post("/api/ai-suggestion", json={})
        self.assertEqual(response.status_code, 422)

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

    def _last_shot(self) -> tuple[Any, Any, Any]:
        """The newest shot, with the engine's and the AI's row for it."""
        from database.database import SessionLocal
        from database.models import DialInLog, Recommendation

        with SessionLocal() as db:
            log = (
                db.query(DialInLog)
                .filter_by(owner=self.api.owner)
                .order_by(DialInLog.id.desc())
                .first()
            )
            assert log is not None
            engine, ai = (
                db.get(Recommendation, i) if i else None
                for i in (log.recommendation_id, log.ai_recommendation_id)
            )
            db.expunge_all()
            return log, engine, ai

    def _ask(self, bean_id: int) -> int:
        body = self.ok(self.api.post("/api/ai-suggestion", json={"bean_id": bean_id}))
        return int(body["recommendation_id"])

    def test_a_shot_keeps_both_proposals_and_what_was_set(self) -> None:
        self.make_setup()
        bean_id = self._coffee("Kochere", "Light", "20")
        engine_id = self.ok(
            self.api.post("/api/recommendation", json={"bean_id": bean_id})
        )["recommendation_id"]
        ai_id = self._ask(bean_id)
        self.log_shot(
            {"bean_id": bean_id},
            actual_grind="27",
            recommendation_id=engine_id,
            ai_recommendation_id=ai_id,
        )
        log, engine, ai = self._last_shot()
        self.assertEqual(float(log.grind_clicks), 27)
        self.assertEqual((engine.id, engine.source), (engine_id, "engine"))
        self.assertEqual((ai.id, ai.source), (ai_id, "ai"))
        self.assertTrue(ai.inputs_json["shown"])

    def test_a_card_the_page_forgot_still_counts_as_seen(self) -> None:
        self.make_setup()
        bean_id = self._coffee("Kochere", "Light", "20")
        ai_id = self._ask(bean_id)
        self.log_shot({"bean_id": bean_id})
        self.assertEqual(self._last_shot()[2].id, ai_id)
        # Used up: the next shot gets its own, made without being seen.
        self.log_shot({"bean_id": bean_id})
        ai = self._last_shot()[2]
        self.assertNotEqual(ai.id, ai_id)
        self.assertFalse(ai.inputs_json["shown"])
        unseen_id = ai.id
        self.log_shot({"bean_id": bean_id})
        self.assertNotEqual(self._last_shot()[2].id, unseen_id)

    def test_an_unasked_ai_is_not_told_the_shot_it_is_compared_on(self) -> None:
        self.make_setup()
        bean_id = self._coffee("Kochere", "Light", "20")
        self.log_shot({"bean_id": bean_id}, actual_grind="33")
        grinds = [s["grind"] for s in self.facts["shots_of_this_coffee"]]
        self.assertEqual(grinds, [20])

    def test_a_scanned_bags_first_shot_keeps_the_engines_recipe(self) -> None:
        self.make_setup()
        scanned = self.scan()
        self.assertIsNotNone(scanned["recommendation_id"])
        self.log_shot(
            scanned["coffee_data"], recommendation_id=scanned["recommendation_id"]
        )
        log, engine, ai = self._last_shot()
        self.assertEqual(engine.id, scanned["recommendation_id"])
        self.assertEqual((engine.bean_id, ai.bean_id), (log.bean_id, log.bean_id))

    def test_a_failing_ai_never_costs_the_shot(self) -> None:
        self.make_setup()
        with patch("core.ai_facts.suggest_shot", side_effect=SuggestionError("nope")):
            self._coffee("Kochere", "Light", "20")
        log, _, ai = self._last_shot()
        self.assertEqual(float(log.grind_clicks), 20)
        self.assertIsNone(ai)

    def test_a_brewed_coffee_with_both_links_can_be_deleted(self) -> None:
        self.make_setup()
        bean_id = self._coffee("Kochere", "Light", "20")
        self.ok(self.api.delete(f"/api/logs/{bean_id}"))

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
        engine = seeded.add_recommendation(source="engine", grind_clicks=20)
        for shown, clicks in ((True, 25), (False, 20)):
            ai = seeded.add_recommendation(
                source="ai", grind_clicks=clicks, inputs_json={"shown": shown}
            )
            seeded.add_shot(
                recommendation_id=engine if shown else None,
                ai_recommendation_id=ai,
                taste_axis="balanced",
                rating=4,
            )
        _, out = run_cli("--owner", seeded.owner)
        self.assertIn("ai      linked 1, followed 0", out)
        self.assertIn("ai (unseen) linked 1, followed 1", out)
        self.assertIn("engine  linked 1, followed 1, tasted right 1", out)


if __name__ == "__main__":
    unittest.main()
