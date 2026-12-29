"""The app's three journeys, end to end through the HTTP API.

Scan a bag, pull a shot, come back to the coffee; manage the library; manage
the hardware. Every request goes through the real routes, the real engine and
a real Postgres -- only the two Gemini calls are stubbed, because they are the
one part that needs the network and neither decides a number.

Each test runs as a fresh Tailscale user, so they are isolated from one another
and from any rows already in the database.
"""

from __future__ import annotations

import io
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from PIL import Image

from _db import DatabaseTestCase, Seeded
from ai.rationale import render_template

_COFFEE = {
    "roaster": "Test Roasters",
    "name": "Kochere",
    "origin": "Ethiopia",
    "process": "Washed",
    "roast_level": "Light",
    "roast_date": None,
}


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (120, 80, 40)).save(buf, format="PNG")
    return buf.getvalue()


def _template_rationale(recipe: Any, label: str, context: str = "") -> Any:
    return render_template(recipe, label), None


def _read_bag(_path: str) -> dict[str, Any]:
    return dict(_COFFEE)


class FlowTestCase(DatabaseTestCase):
    """Stubs Gemini, and gives every user a measured grinder to work with."""

    def setUp(self) -> None:
        super().setUp()
        self._patches = ExitStack()
        self._patches.enter_context(
            patch("core.engine.write_rationale", _template_rationale)
        )
        self._patches.enter_context(
            patch("core.routes.recipe.analyze_coffee_bag", _read_bag)
        )

    def tearDown(self) -> None:
        self._patches.close()
        super().tearDown()

    def make_setup(self, api: Any = None) -> dict[str, Any]:
        """A K6-like grinder on a fixed-temperature machine, made active."""
        api = api or self.api
        grinder = self.ok(
            api.post(
                "/api/equipment/library",
                json={
                    "type": "grinder",
                    "brand": "Test",
                    "model": "Hand grinder",
                    "grind_min_clicks": 0,
                    "grind_max_clicks": 180,
                    "grind_step_clicks": 1,
                    "grind_um_per_click": 16,
                    "finer_direction": "lower_is_finer",
                },
            )
        )["equipment"]
        machine = self.ok(
            api.post(
                "/api/equipment/library",
                json={
                    "type": "espresso_machine",
                    "brand": "Test",
                    "model": "Brewer",
                },
            )
        )["equipment"]
        return self.choose(grinder, machine, api)

    def choose(self, grinder: Any, machine: Any, api: Any = None) -> dict[str, Any]:
        body = {"grinder_id": grinder["id"], "machine_id": machine["id"]}
        return self.ok((api or self.api).put("/api/gear", json=body))

    def scan(self, api: Any = None) -> dict[str, Any]:
        api = api or self.api
        return self.ok(
            api.post("/api/analyze", files={"file": ("bag.png", _png(), "image/png")})
        )

    def log_shot(self, coffee: dict[str, Any], **fields: Any) -> None:
        body = {
            "coffee_data": coffee,
            "actual_grind": "20",
            "dose_g": 18.0,
            "yield_g": 36.0,
            "time_s": 27.6,
            "taste_axis": "balanced",
        }
        body.update(fields)
        self.ok(self.api.post("/api/feedback", json=body))

    def only_coffee(self, api: Any = None) -> dict[str, Any]:
        entries = self.ok((api or self.api).get("/api/logs"))["entries"]
        self.assertEqual(len(entries), 1, entries)
        return entries[0]


class TestScanAndPull(FlowTestCase):
    def test_a_scan_returns_a_recipe_and_keeps_the_photo(self) -> None:
        self.make_setup()
        body = self.scan()

        self.assertEqual(body["coffee_data"]["name"], "Kochere")
        self.assertIn("image_name", body["coffee_data"])
        recipe = body["recipe"]
        # A first shot on a grinder with a known um/click: the physics estimate.
        self.assertEqual(recipe["basis"], "prior")
        self.assertIsNotNone(recipe["grind_clicks"])
        self.assertEqual(body["rationale"]["headline"][:5], "grind")

    def test_a_new_bag_starts_at_a_roast_aware_dose_and_the_recipe_agrees(
        self,
    ) -> None:
        """Regression: the field said 18.5 g above a recipe worked out for 16 g."""
        self.make_setup()
        body = self.scan()
        self.assertEqual(body["coffee_data"]["preferred_dose_g"], 18.5)
        self.assertTrue(body["coffee_data"]["dose_from_roast"])
        self.assertEqual(body["recipe"]["dose_g"], 18.5)
        self.assertEqual(body["recipe"]["yield_g"], 37.0)

    def test_the_starting_dose_is_a_fill_of_the_brewers_basket(self) -> None:
        setup = self.make_setup()
        machine_id = setup["machine"]["id"]
        self.ok(
            self.api.put(
                f"/api/equipment/library/{machine_id}",
                json={
                    "type": "espresso_machine",
                    "brand": "Test",
                    "model": "Brewer",
                    "basket_size_g": 14,
                },
            )
        )
        body = self.scan()
        # Light roast in a 14 g basket, not the 18 g table's 18.5.
        self.assertEqual(body["coffee_data"]["preferred_dose_g"], 14.5)
        self.assertEqual(body["recipe"]["dose_g"], 14.5)

    def test_only_the_first_recipe_on_a_coffee_asks_gemini(self) -> None:
        self.make_setup()
        with patch(
            "core.engine.write_rationale", side_effect=_template_rationale
        ) as writer:
            scan = self.scan()
            self.assertEqual(writer.call_count, 1, "a scan is explained")
            self.log_shot(scan["coffee_data"])
            bean_id = self.only_coffee()["bean_id"]

            self.ok(
                self.api.post(
                    "/api/recommendation",
                    json={"bean_id": bean_id, "dose_g": 19, "explain": False},
                )
            )
            self.assertEqual(writer.call_count, 1, "a dose change is not")

            # Opening the coffee, and an older client that sends no flag, are.
            self.ok(self.api.post("/api/recommendation", json={"bean_id": bean_id}))
            self.assertEqual(writer.call_count, 2)

    def test_a_shot_logged_after_a_scan_lands_in_the_library(self) -> None:
        self.make_setup()
        scan = self.scan()
        self.log_shot(scan["coffee_data"])

        coffee = self.only_coffee()
        self.assertEqual(coffee["bean_name"], "Kochere")
        self.assertEqual(coffee["logs_count"], 1)
        latest = coffee["latest_log"]
        self.assertEqual(latest["time_s"], 28, "tenths are rounded to the second")
        self.assertEqual(
            latest["image_url"], f"/api/log-images/{scan['coffee_data']['image_name']}"
        )
        image = self.api.get(latest["image_url"])
        self.assertEqual(image.status_code, 200)

        shots = self.ok(self.api.get(f"/api/beans/{coffee['bean_id']}/shots"))
        self.assertEqual(len(shots["shots"]), 1)
        shot = shots["shots"][0]
        self.assertEqual(shot["data_quality"], "measured")
        self.assertEqual(shot["band"], "in")
        self.assertEqual(shot["grind_clicks"], 20.0)

    def test_editing_the_coffee_keeps_its_latest_shot_measured(self) -> None:
        # The edit form carries no taste field. Grading the shot from the form
        # alone demoted a balanced shot to 'partial' -- out of calibration --
        # the moment the coffee's roast date was corrected.
        self.make_setup()
        scan = self.scan()
        self.log_shot(scan["coffee_data"])
        entry = self.only_coffee()
        bean = {
            "roaster": entry["roaster"] or "Roaster",
            "name": entry["bean_name"],
            "origin": entry["origin"] or "Ethiopia",
            "process": entry["process"] or "Washed",
            "roast_level": entry["roast_level"] or "Light",
            "roast_date": "2026-09-02",
        }
        form = {"grind_setting": "20", "dose_g": 18.0, "yield_g": 36.0, "time_s": 28}

        def latest() -> dict[str, Any]:
            url = f"/api/beans/{entry['bean_id']}/shots"
            shot: dict[str, Any] = self.ok(self.api.get(url))["shots"][0]
            return shot

        self.ok(
            self.api.put(f"/api/logs/{entry['bean_id']}", json={**bean, "log": form})
        )
        shot = latest()
        self.assertEqual(shot["data_quality"], "measured")
        self.assertEqual(shot["taste_axis"], "balanced")

        # No shot details at all: the shot is left exactly as it was.
        self.ok(self.api.put(f"/api/logs/{entry['bean_id']}", json=bean))
        shot = latest()
        self.assertEqual(shot["data_quality"], "measured")
        self.assertEqual(shot["time_s"], 28)

        # Clearing a measurement still demotes it.
        no_time = {**form, "time_s": None}
        self.ok(
            self.api.put(f"/api/logs/{entry['bean_id']}", json={**bean, "log": no_time})
        )
        self.assertEqual(latest()["data_quality"], "partial")

    def test_a_fast_shot_that_tasted_right_is_not_reported_as_a_miss(self) -> None:
        # The engine keeps a balanced shot wherever the clock landed, so the
        # history must say so beside the band rather than only "ran fast".
        self.make_setup()
        scan = self.scan()
        self.log_shot(scan["coffee_data"], time_s=16.0, taste_axis="balanced")
        self.log_shot(scan["coffee_data"], time_s=16.0, taste_axis="sour")
        bean_id = self.only_coffee()["bean_id"]

        sour, balanced = self.ok(self.api.get(f"/api/beans/{bean_id}/shots"))["shots"]
        self.assertEqual(balanced["band"], "fast")
        self.assertTrue(balanced["tasted_right"])
        self.assertEqual(sour["band"], "fast")
        self.assertFalse(sour["tasted_right"])

    def test_returning_to_a_coffee_works_from_its_own_shots(self) -> None:
        self.make_setup()
        scan = self.scan()
        # Ran fast: the next setting has to be finer (lower on this grinder).
        self.log_shot(scan["coffee_data"], time_s=18.0, taste_axis="sour")
        bean_id = self.only_coffee()["bean_id"]

        body = self.ok(self.api.post("/api/recommendation", json={"bean_id": bean_id}))
        self.assertEqual(body["coffee_data"]["bean_id"], bean_id)
        self.assertEqual(body["recipe"]["basis"], "history")
        self.assertLess(body["recipe"]["grind_clicks"], 20.0)
        self.assertIsNotNone(body["recommendation_id"])

    def test_a_new_coffee_on_a_brewed_setup_is_solved_from_the_grinder_law(
        self,
    ) -> None:
        """Regression: storing a 'setup_law' recipe broke ck_recommendations_basis.

        A saved coffee with no shots of its own, on a setup that has history,
        gets its first setting from the setup's fitted law. The constraint
        predated that basis, so every such request was a 500.
        """
        from database.database import SessionLocal
        from database.models import Bean, Recommendation

        self.make_setup()
        self.log_shot(self.scan()["coffee_data"])
        with SessionLocal() as db:
            bean = Bean(
                owner=self.api.owner,
                roaster="Other Roasters",
                name="Bom Dia",
                origin="Brazil",
                process="Natural",
                roast_level="Medium",
            )
            db.add(bean)
            db.commit()
            bean_id = bean.id

        body = self.ok(self.api.post("/api/recommendation", json={"bean_id": bean_id}))
        self.assertEqual(body["recipe"]["basis"], "setup_law")
        self.assertIsNotNone(body["recipe"]["grind_clicks"])
        with SessionLocal() as db:
            stored = db.get(Recommendation, body["recommendation_id"])
            assert stored is not None
            self.assertEqual(stored.basis, "setup_law")

    def test_the_stored_recommendation_carries_what_a_backtest_needs(self) -> None:
        self.make_setup()
        scan = self.scan()
        self.log_shot(scan["coffee_data"], time_s=18.0)
        bean_id = self.only_coffee()["bean_id"]
        body = self.ok(self.api.post("/api/recommendation", json={"bean_id": bean_id}))

        from core.engine import ENGINE_VERSION
        from database.database import SessionLocal
        from database.models import Recommendation

        with SessionLocal() as db:
            row = db.get(Recommendation, body["recommendation_id"])
            assert row is not None and row.inputs_json is not None
            self.assertEqual(row.engine_version, ENGINE_VERSION)
            for key in (
                "gamma",
                "preinfusion_s",
                "pause_s",
                "prep_experiment",
                "suggestion_dose_g",
            ):
                self.assertIn(key, row.inputs_json)

    def test_a_repeated_preinfusion_habit_is_labelled_as_usual(self) -> None:
        self.make_setup()
        scan = self.scan()
        self.assertFalse(scan["recipe"]["prep_is_usual"])
        self.log_shot(scan["coffee_data"], preinfusion_s=8.0, pause_s=4.0)
        bean_id = self.only_coffee()["bean_id"]
        recipe = self.ok(
            self.api.post("/api/recommendation", json={"bean_id": bean_id})
        )["recipe"]
        self.assertEqual((recipe["preinfusion_s"], recipe["pause_s"]), (8.0, 4.0))
        self.assertTrue(recipe["prep_is_usual"])

    def test_the_fit_view_shows_the_pass_the_recipe_came_from(self) -> None:
        self.make_setup()
        scan = self.scan()
        self.log_shot(scan["coffee_data"], actual_grind="20", time_s=18.0)
        self.log_shot(scan["coffee_data"], actual_grind="16", time_s=27.0)
        bean_id = self.only_coffee()["bean_id"]

        recipe = self.ok(
            self.api.post("/api/recommendation", json={"bean_id": bean_id})
        )["recipe"]
        fit = self.ok(self.api.get(f"/api/fit?bean_id={bean_id}"))
        self.assertEqual(fit["recipe"]["grind_clicks"], recipe["grind_clicks"])
        self.assertEqual(len(fit["shots"]), 2)
        self.assertTrue(any(b["is_current"] for b in fit["beans"]))

        # Another user's coffee is not theirs to inspect.
        other = self.another_user()
        self.make_setup(other)
        self.assertEqual(other.get(f"/api/fit?bean_id={bean_id}").status_code, 404)

    def test_channeling_that_keeps_coming_back_suggests_less_coffee(self) -> None:
        self.make_setup()
        scan = self.scan()
        # Each finer setting ran clearly *faster*: the water is finding a channel.
        for grind, time_s in (("30", 26.0), ("28", 22.0), ("26", 20.0)):
            self.log_shot(scan["coffee_data"], actual_grind=grind, time_s=time_s)
        bean_id = self.only_coffee()["bean_id"]

        body = self.ok(self.api.post("/api/recommendation", json={"bean_id": bean_id}))
        self.assertIn("grind_channeling_floor", body["recipe"]["guardrails_hit"])
        suggestion = body["suggestion"]
        self.assertEqual(suggestion["kind"], "use_less_coffee")
        self.assertEqual(suggestion["dose_g"], 14.5)
        self.assertEqual(suggestion["yield_g"], body["recipe"]["yield_g"])
        # The recipe itself is untouched by it.
        self.assertEqual(body["recipe"]["dose_g"], 18.0)

    def test_a_coffee_that_is_dialling_in_normally_gets_no_suggestion(self) -> None:
        self.make_setup()
        self.log_shot(self.scan()["coffee_data"])
        bean_id = self.only_coffee()["bean_id"]
        body = self.ok(self.api.post("/api/recommendation", json={"bean_id": bean_id}))
        self.assertIsNone(body["suggestion"])

    def test_the_dose_on_screen_is_the_dose_the_recipe_is_for(self) -> None:
        """Regression: a coffee with a shot ignored the dose field entirely."""
        self.make_setup()
        self.log_shot(self.scan()["coffee_data"], dose_g=18.0, yield_g=36.0)
        bean_id = self.only_coffee()["bean_id"]

        # Opening the coffee: its own dose, not the user's 16 g default.
        body = self.ok(self.api.post("/api/recommendation", json={"bean_id": bean_id}))
        self.assertEqual(body["recipe"]["dose_g"], 18.0)
        self.assertEqual(body["coffee_data"]["preferred_dose_g"], 18.0)

        # Asking for 20 g gets a 20 g recipe at the same ratio.
        body = self.ok(
            self.api.post(
                "/api/recommendation", json={"bean_id": bean_id, "dose_g": 20}
            )
        )
        self.assertEqual(body["recipe"]["dose_g"], 20.0)
        self.assertEqual(body["recipe"]["yield_g"], 40.0)
        self.assertEqual(body["coffee_data"]["preferred_dose_g"], 20.0)

    def test_the_second_shot_keeps_the_bag_photo_on_the_card(self) -> None:
        self.make_setup()
        scan = self.scan()
        self.log_shot(scan["coffee_data"])
        bean_id = self.only_coffee()["bean_id"]
        self.log_shot({**scan["coffee_data"], "bean_id": bean_id, "image_name": None})

        coffee = self.only_coffee()
        self.assertEqual(coffee["logs_count"], 2)
        self.assertIsNotNone(coffee["latest_log"]["image_url"])

    def test_an_incomplete_shot_is_kept_out_of_calibration(self) -> None:
        self.make_setup()
        scan = self.scan()
        self.log_shot(scan["coffee_data"], time_s=None)
        bean_id = self.only_coffee()["bean_id"]

        shot = self.ok(self.api.get(f"/api/beans/{bean_id}/shots"))["shots"][0]
        self.assertEqual(shot["data_quality"], "partial")
        body = self.ok(self.api.post("/api/recommendation", json={"bean_id": bean_id}))
        self.assertEqual(body["recipe"]["basis"], "prior")


class TestShotRating(FlowTestCase):
    def shots(self) -> list[dict[str, Any]]:
        url = f"/api/beans/{self.only_coffee()['bean_id']}/shots"
        shots: list[dict[str, Any]] = self.ok(self.api.get(url))["shots"]
        return shots

    def test_a_rated_shot_is_saved_and_shown_in_history(self) -> None:
        self.make_setup()
        coffee = self.scan()["coffee_data"]
        self.log_shot(coffee, rating=4)

        self.assertEqual(self.shots()[0]["rating"], 4)

    def test_a_rating_outside_one_to_five_is_rejected(self) -> None:
        self.make_setup()
        coffee = self.scan()["coffee_data"]
        for rating in (6, 0):
            response = self.api.post(
                "/api/feedback", json={"coffee_data": coffee, "rating": rating}
            )
            self.assertEqual(response.status_code, 422, rating)

    def test_feedback_without_a_rating_still_saves(self) -> None:
        # An older cached client sends no `rating` key at all.
        self.make_setup()
        coffee = self.scan()["coffee_data"]
        self.log_shot(coffee)

        shot = self.shots()[0]
        self.assertIsNone(shot["rating"])
        self.assertEqual(shot["data_quality"], "measured")

    def test_a_drying_shot_with_no_taste_is_measured(self) -> None:
        self.make_setup()
        coffee = self.scan()["coffee_data"]
        self.log_shot(coffee, taste_axis=None, astringent=True)

        self.assertEqual(self.shots()[0]["data_quality"], "measured")

    def test_editing_the_coffee_keeps_a_drying_only_shot_measured(self) -> None:
        self.make_setup()
        coffee = self.scan()["coffee_data"]
        self.log_shot(coffee, taste_axis=None, astringent=True)
        entry = self.only_coffee()
        bean = {
            "roaster": entry["roaster"] or "Roaster",
            "name": entry["bean_name"],
            "origin": entry["origin"] or "Ethiopia",
            "process": entry["process"] or "Washed",
            "roast_level": entry["roast_level"] or "Light",
            "roast_date": "2026-09-02",
        }
        form = {"grind_setting": "20", "dose_g": 18.0, "yield_g": 36.0, "time_s": 28}
        self.ok(
            self.api.put(f"/api/logs/{entry['bean_id']}", json={**bean, "log": form})
        )

        self.assertEqual(self.shots()[0]["data_quality"], "measured")


class TestScanFailures(FlowTestCase):
    def test_an_unreadable_bag_says_what_to_do(self) -> None:
        self.make_setup()
        from ai.vision import VisionError

        def fail(_image: bytes) -> dict[str, Any]:
            raise VisionError("gemini-3.8-flash: invalid JSON schema in response")

        with patch("core.routes.recipe.analyze_coffee_bag", fail):
            response = self.api.post(
                "/api/analyze", files={"file": ("bag.png", _png(), "image/png")}
            )
        self.assertEqual(response.status_code, 422)
        self.assertIn("could not be read", response.json()["detail"])

    def test_a_format_that_cannot_be_decoded_is_refused_up_front(self) -> None:
        self.make_setup()
        response = self.api.post(
            "/api/analyze", files={"file": ("bag.heic", b"....", "image/heic")}
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("JPEG, PNG or WebP", response.json()["detail"])

    def test_an_oversized_upload_is_refused(self) -> None:
        self.make_setup()
        from core.routes.recipe import MAX_UPLOAD_BYTES

        big = b"\xff" * (MAX_UPLOAD_BYTES + 10)
        response = self.api.post(
            "/api/analyze", files={"file": ("bag.jpg", big, "image/jpeg")}
        )
        self.assertEqual(response.status_code, 413)


class TestLibrary(FlowTestCase):
    def test_a_coffee_can_be_added_edited_and_deleted_by_hand(self) -> None:
        self.make_setup()
        created = self.ok(
            self.api.post(
                "/api/logs/manual",
                json={
                    "roaster": "Hand",
                    "name": "Typed In",
                    "origin": "Brazil",
                    "process": "Natural",
                    "roast_level": "Medium",
                    "log": {"grind_setting": "22", "time_s": 29, "yield_g": 36},
                },
            )
        )
        bean_id = created["bean_id"]

        self.ok(
            self.api.put(
                f"/api/logs/{bean_id}",
                json={
                    "roaster": "Hand",
                    "name": "Typed In",
                    "origin": "Brazil",
                    "process": "Natural",
                    "roast_level": "Dark",
                    "log": {"grind_setting": "24", "time_s": 30, "rating": 4},
                },
            )
        )
        coffee = self.only_coffee()
        self.assertEqual(coffee["roast_level"], "Dark")
        self.assertEqual(coffee["latest_log"]["grind_setting"], "24")
        self.assertEqual(coffee["logs_count"], 1, "an edit changes the shot in place")

        self.ok(self.api.delete(f"/api/logs/{bean_id}"))
        self.assertEqual(self.ok(self.api.get("/api/logs"))["entries"], [])

    def test_the_roast_date_can_be_corrected_by_hand(self) -> None:
        """A scan that misread the year is fixed from the edit form."""
        self.make_setup()
        record: dict[str, Any] = {
            "roaster": "Hand",
            "name": "Nicaragua",
            "origin": "Nicaragua",
            "process": "Washed",
            "roast_level": "Medium",
            "roast_date": "2026-09-20",
            "log": {"grind_setting": "22"},
        }
        bean_id = self.ok(self.api.post("/api/logs/manual", json=record))["bean_id"]
        self.assertEqual(self.only_coffee()["roast_date"], "2026-09-20")

        record["roast_date"] = "2026-09-25"
        self.ok(self.api.put(f"/api/logs/{bean_id}", json=record))
        self.assertEqual(self.only_coffee()["roast_date"], "2026-09-25")

        # A client that does not send the field leaves the date alone.
        del record["roast_date"]
        self.ok(self.api.put(f"/api/logs/{bean_id}", json=record))
        self.assertEqual(self.only_coffee()["roast_date"], "2026-09-25")

        record["roast_date"] = None
        self.ok(self.api.put(f"/api/logs/{bean_id}", json=record))
        self.assertIsNone(self.only_coffee()["roast_date"])

        record["roast_date"] = "2999-01-01"
        response = self.api.put(f"/api/logs/{bean_id}", json=record)
        self.assertEqual(response.status_code, 422)

    def test_a_coffee_with_recommendations_can_still_be_deleted(self) -> None:
        """Regression: the recommendations FK once made coffees undeletable."""
        self.make_setup()
        self.log_shot(self.scan()["coffee_data"])
        bean_id = self.only_coffee()["bean_id"]
        self.ok(self.api.post("/api/recommendation", json={"bean_id": bean_id}))

        self.ok(self.api.delete(f"/api/logs/{bean_id}"))
        self.assertEqual(self.ok(self.api.get("/api/logs"))["entries"], [])

    def test_one_user_cannot_see_or_touch_another_users_coffee(self) -> None:
        self.make_setup()
        self.log_shot(self.scan()["coffee_data"])
        bean_id = self.only_coffee()["bean_id"]

        stranger = self.another_user()
        self.make_setup(stranger)
        self.assertEqual(self.ok(stranger.get("/api/logs"))["entries"], [])
        self.assertEqual(stranger.get(f"/api/beans/{bean_id}/shots").status_code, 404)
        self.assertEqual(
            stranger.post("/api/recommendation", json={"bean_id": bean_id}).status_code,
            404,
        )
        self.assertEqual(stranger.delete(f"/api/logs/{bean_id}").status_code, 404)
        self.assertEqual(len(self.ok(self.api.get("/api/logs"))["entries"]), 1)


class TestACoffeeAlreadyInTheLibrary(FlowTestCase):
    """The same coffee again: opened rather than duplicated, and said so."""

    def rescan(self, **printed: Any) -> dict[str, Any]:
        """Scan a bag that reads like _COFFEE except for `printed`."""

        def read(_path: str) -> dict[str, Any]:
            return {**_COFFEE, **printed}

        with patch("core.routes.recipe.analyze_coffee_bag", read):
            return self.scan()

    def add(self, **fields: Any) -> dict[str, Any]:
        body = {**_COFFEE, "log": {"grind_setting": "22"}, **fields}
        return self.ok(self.api.post("/api/logs/manual", json=body))

    def test_a_first_scan_matches_nothing(self) -> None:
        self.make_setup()
        self.assertIsNone(self.scan()["library_match"])

    def test_a_rescan_says_the_coffee_is_known(self) -> None:
        self.make_setup()
        self.log_shot(self.scan()["coffee_data"])

        again = self.scan()

        self.assertEqual(again["library_match"], {"new_roast_date": None})
        self.assertEqual(again["coffee_data"]["bean_id"], self.only_coffee()["bean_id"])

    def test_a_new_bag_offers_its_roast_date_but_does_not_apply_it(self) -> None:
        self.make_setup()
        old = (date.today() - timedelta(days=40)).isoformat()
        new = date.today() - timedelta(days=5)
        self.log_shot(self.rescan(roast_date=old)["coffee_data"])

        again = self.rescan(roast_date=new.strftime("%d.%m.%Y"))

        self.assertEqual(again["library_match"]["new_roast_date"], new.isoformat())
        # The card describes the coffee the recipe was computed for.
        self.assertEqual(again["coffee_data"]["roast_date"], old)
        self.assertEqual(self.only_coffee()["roast_date"], old)

    def test_the_same_or_an_unreadable_roast_date_offers_nothing(self) -> None:
        self.make_setup()
        stored = (date.today() - timedelta(days=5)).isoformat()
        self.log_shot(self.rescan(roast_date=stored)["coffee_data"])
        for printed in (stored, None, "2019-01-01"):
            with self.subTest(printed=printed):
                match = self.rescan(roast_date=printed)["library_match"]
                self.assertIsNone(match["new_roast_date"])

    def test_a_rescan_keeps_the_new_photo(self) -> None:
        self.make_setup()
        self.log_shot(self.scan()["coffee_data"])
        self.assertTrue(self.scan()["coffee_data"]["image_name"])

    def test_the_roast_date_can_be_set_alone(self) -> None:
        self.make_setup()
        self.log_shot(self.scan()["coffee_data"])
        before = self.only_coffee()
        fresh = (date.today() - timedelta(days=5)).isoformat()
        url = f"/api/beans/{before['bean_id']}/roast-date"

        self.ok(self.api.put(url, json={"roast_date": fresh}))

        self.assertEqual(self.only_coffee(), {**before, "roast_date": fresh})
        future = self.api.put(url, json={"roast_date": "2999-01-01"})
        self.assertEqual(future.status_code, 422)
        stranger = self.another_user().put(url, json={"roast_date": fresh})
        self.assertEqual(stranger.status_code, 404)

    def test_adding_a_known_coffee_by_hand_asks_first(self) -> None:
        self.make_setup()
        first = self.add()
        self.assertIsNone(first["existing"])

        # Spelled a little differently, as a second typing would be.
        second = self.add(name="kochere ", if_exists="ask")

        self.assertEqual(second["status"], "exists")
        self.assertEqual(second["bean_id"], first["bean_id"])
        self.assertEqual(
            second["existing"],
            {"name": "Kochere", "roaster": "Test Roasters", "shots_count": 1},
        )
        self.assertEqual(self.only_coffee()["logs_count"], 1)

    def test_a_known_coffee_can_still_be_added_separately(self) -> None:
        self.make_setup()
        first = self.add(if_exists="ask")
        self.assertEqual(first["status"], "created")
        # What "Add as a separate coffee" sends, and what an older client does.
        for extra in ({"if_exists": "add"}, {}):
            with self.subTest(extra=extra):
                other = self.add(**extra)
                self.assertEqual(other["status"], "created")
                self.assertNotEqual(other["bean_id"], first["bean_id"])

    def test_another_users_coffee_is_not_a_match(self) -> None:
        self.make_setup()
        self.add()
        stranger = self.another_user()
        self.make_setup(stranger)
        body = {**_COFFEE, "if_exists": "ask"}
        created = self.ok(stranger.post("/api/logs/manual", json=body))
        self.assertEqual(created["status"], "created")


class TestSettings(FlowTestCase):
    def test_the_default_dose_is_per_user(self) -> None:
        self.ok(self.api.put("/api/settings/dose", json={"dose_g": 17.5}))
        self.assertEqual(self.ok(self.api.get("/api/settings"))["dose_g"], 17.5)
        self.assertEqual(
            self.ok(self.another_user().get("/api/settings"))["dose_g"], 16.0
        )


class TestGear(FlowTestCase):
    """One current grinder and one current machine; their history is a pair's."""

    def _pairs(self, owner: str | None = None) -> list[Any]:
        from database.database import SessionLocal
        from database.models import BrewSetup

        with SessionLocal() as db:
            return (
                db.query(BrewSetup)
                .filter(BrewSetup.owner == (owner or self.api.owner))
                .order_by(BrewSetup.id)
                .all()
            )

    def _add(self, kind: str, model: str, api: Any = None) -> dict[str, Any]:
        return self.ok(
            (api or self.api).post(
                "/api/equipment/library",
                json={"type": kind, "brand": "Test", "model": model},
            )
        )["equipment"]

    def _delete(self, item: dict[str, Any]) -> Any:
        return self.api.delete(f"/api/equipment/library/{item['id']}")

    def test_a_new_user_has_no_gear_and_no_recipe(self) -> None:
        gear = self.ok(self.api.get("/api/gear"))
        self.assertIsNone(gear["grinder"])
        self.assertIsNone(gear["machine"])
        refused = self.api.post(
            "/api/recommendation", json={"coffee_data": {"name": "Kochere"}}
        )
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(
            refused.json()["detail"], "Choose your grinder and machine first"
        )
        self.assertEqual(self._pairs(), [])

    def test_the_choice_is_remembered(self) -> None:
        chosen = self.make_setup()
        self.assertEqual(self.ok(self.api.get("/api/gear")), chosen)
        self.assertEqual(chosen["grinder"]["model"], "Hand grinder")
        self.assertTrue(chosen["grinder"]["editable"])

    def test_a_value_can_be_taken_back(self) -> None:
        url = "/api/equipment/library"
        entry = {"type": "grinder", "brand": "Test", "model": "Undo"}
        known = {**entry, "grind_max_clicks": 40, "grind_um_per_click": 8}
        item = self.ok(self.api.post(url, json=known))["equipment"]
        body = {**entry, "grind_max_clicks": None}
        saved = self.ok(self.api.put(f"{url}/{item['id']}", json=body))["equipment"]
        self.assertIsNone(saved["grind_max_clicks"])
        self.assertEqual(saved["grind_um_per_click"], 8, "left out means unchanged")

    def test_adding_the_same_thing_twice_is_one_entry(self) -> None:
        first = self._add("grinder", "Mine")
        self.assertEqual(self._add("grinder", " mine ")["id"], first["id"])
        self.assertNotEqual(self._add("grinder", "Mine+")["id"], first["id"])
        self.assertNotEqual(self._add("espresso_machine", "Mine")["id"], first["id"])
        stranger = self.another_user()
        self.assertNotEqual(self._add("grinder", "Mine", stranger)["id"], first["id"])

    def test_saving_twice_at_once_makes_one_entry(self) -> None:
        with ThreadPoolExecutor(4) as pool:
            added = list(pool.map(self._add, ["grinder"] * 4, ["Tapped"] * 4))
        self.assertEqual(len({item["id"] for item in added}), 1)

    def test_switching_back_brings_the_history_back(self) -> None:
        first = self.make_setup()
        self.log_shot(self.scan()["coffee_data"])
        self.choose(self._add("grinder", "Other"), first["machine"])
        self.choose(first["grinder"], first["machine"])

        bean_id = self.only_coffee()["bean_id"]
        fit = self.ok(self.api.get(f"/api/fit?bean_id={bean_id}"))
        self.assertEqual(len(fit["shots"]), 1)
        self.assertEqual(len(self._pairs()), 2)

    def test_the_pair_with_the_most_shots_wins(self) -> None:
        """Someone with two setups of the same gear keeps the one they brew on."""
        from core.setups import choose_gear
        from database.database import SessionLocal
        from database.models import BrewSetup, Equipment

        seeded = Seeded()
        with SessionLocal() as db:
            newer = BrewSetup(
                owner=seeded.owner,
                name="Second",
                grinder_id=seeded.grinder_id,
                machine_id=seeded.machine_id,
            )
            db.add(newer)
            db.commit()
            newer_id = newer.id
        seeded.add_shot(setup_id=newer_id)
        with SessionLocal() as db:
            grinder = db.get_one(Equipment, seeded.grinder_id)
            machine = db.get_one(Equipment, seeded.machine_id)
            self.assertEqual(
                choose_gear(db, seeded.owner, grinder, machine).id, newer_id
            )

    def test_choosing_twice_at_once_makes_one_pair(self) -> None:
        grinder, machine = (
            self._add("grinder", "G"),
            self._add("espresso_machine", "M"),
        )
        with ThreadPoolExecutor(4) as pool:
            for choice in [
                pool.submit(self.choose, grinder, machine) for _ in range(4)
            ]:
                choice.result()
        self.assertEqual(len(self._pairs()), 1)

    def test_gear_must_be_of_the_right_type(self) -> None:
        grinder = self._add("grinder", "G")
        body = {"grinder_id": grinder["id"], "machine_id": grinder["id"]}
        self.assertEqual(self.api.put("/api/gear", json=body).status_code, 400)

    def test_unused_gear_can_be_deleted_after_switching_away(self) -> None:
        old = self.make_setup()
        self.scan()  # a recipe for a bag nobody brewed is not history
        refused = self._delete(old["grinder"])
        self.assertEqual(refused.status_code, 400)
        self.assertIn("choose another", refused.json()["detail"].lower())

        self.choose(self._add("grinder", "Other"), old["machine"])
        self.ok(self._delete(old["grinder"]))
        self.assertEqual(len(self._pairs()), 1)

    def test_gear_with_shots_is_kept(self) -> None:
        old = self.make_setup()
        self.log_shot(self.scan()["coffee_data"])
        self.choose(self._add("grinder", "Other"), old["machine"])
        refused = self._delete(old["grinder"])
        self.assertEqual(refused.status_code, 400)
        self.assertIn("shots", refused.json()["detail"])

    def test_gear_somebody_else_brews_with_is_kept(self) -> None:
        mine = self._add("grinder", "Lent")
        friend = self.another_user()
        self.choose(mine, self._add("espresso_machine", "M", friend), friend)
        refused = self._delete(mine)
        self.assertEqual(refused.status_code, 400)
        self.assertIn("someone else", refused.json()["detail"].lower())
        self.assertEqual(len(self._pairs(friend.owner)), 1)

    def test_a_fresh_database_knows_what_a_k6_can_do(self) -> None:
        """Nobody can edit the shared entry, so a blank would stay blank."""
        from core import db_bootstrap

        session = MagicMock()
        session.query.return_value.first.return_value = None
        with patch.object(db_bootstrap, "SessionLocal", return_value=session):
            db_bootstrap.seed_baseline_equipment()
        rows = {row.model: row for row in session.add_all.call_args.args[0]}
        k6 = rows["K6"]
        self.assertEqual((k6.grind_min_clicks, k6.grind_step_clicks), (0, 1))
        self.assertEqual(k6.grind_um_per_click, 16)
        self.assertEqual(k6.finer_direction, "lower_is_finer")

    def test_the_old_setup_routes_are_gone(self) -> None:
        for path in ("/api/setups", "/api/equipment"):
            self.assertEqual(self.api.get(path).status_code, 404, path)


class TestEquipmentOwnership(FlowTestCase):
    """Anyone may pick any entry; only whoever added it may change it."""

    def _grinder(self, api: Any) -> dict[str, Any]:
        return self.ok(
            api.post(
                "/api/equipment/library",
                json={"type": "grinder", "brand": "Mine", "model": "G1"},
            )
        )["equipment"]

    def _edit(self, api: Any, item: dict[str, Any]) -> Any:
        return api.put(
            f"/api/equipment/library/{item['id']}",
            json={
                "type": "grinder",
                "brand": "Mine",
                "model": "G1",
                "grind_um_per_click": 20,
            },
        )

    def test_the_creator_can_edit_and_delete_their_own_entry(self) -> None:
        item = self._grinder(self.api)
        self.assertTrue(item["editable"])
        self.assertFalse(item["shared"])
        edited = self.ok(self._edit(self.api, item))["equipment"]
        self.assertEqual(edited["grind_um_per_click"], 20.0)
        self.ok(self.api.delete(f"/api/equipment/library/{item['id']}"))

    def test_nobody_else_can_change_it(self) -> None:
        """Regression: any friend could rewrite a grinder another one relied on."""
        item = self._grinder(self.api)
        stranger = self.another_user()

        listed = self.ok(stranger.get("/api/equipment/library"))["grinders"]
        mine = next(g for g in listed if g["id"] == item["id"])
        self.assertFalse(mine["editable"], "others can see and pick it, not edit it")

        self.assertEqual(self._edit(stranger, item).status_code, 403)
        self.assertEqual(
            stranger.delete(f"/api/equipment/library/{item['id']}").status_code, 403
        )
        # ...but they can still brew with it.
        machine = self.ok(
            stranger.post(
                "/api/equipment/library",
                json={"type": "espresso_machine", "brand": "Their", "model": "M"},
            )
        )["equipment"]
        self.choose(item, machine, stranger)

    def test_shared_entries_are_read_only(self) -> None:
        from database.database import SessionLocal
        from database.models import Equipment

        with SessionLocal() as db:
            db.add(Equipment(type="grinder", brand="Shared", model="G"))
            db.commit()
        library = self.ok(self.api.get("/api/equipment/library"))
        grinder = next(item for item in library["grinders"] if item["shared"])
        self.assertEqual(self._edit(self.api, grinder).status_code, 403)
        self.assertEqual(
            self.api.delete(f"/api/equipment/library/{grinder['id']}").status_code, 403
        )

    def test_equipment_type_is_grinder_or_espresso_machine(self) -> None:
        for kind in ("filter", "other"):
            response = self.api.post(
                "/api/equipment/library",
                json={"type": kind, "brand": "B", "model": "M"},
            )
            self.assertEqual(response.status_code, 422, kind)

    def test_the_old_whole_setup_rename_routes_are_gone(self) -> None:
        for path in ("/api/equipment/grinder", "/api/equipment/machine"):
            response = self.api.put(path, json={"brand": "x", "model": "y"})
            self.assertIn(response.status_code, (404, 405), path)


class TestEquipmentOwnerBackfill(DatabaseTestCase):
    """Migration 0007: who gets an existing, pre-ownership equipment row."""

    def test_a_row_used_by_one_owner_is_theirs_and_a_shared_one_stays_shared(
        self,
    ) -> None:
        import importlib.util
        from pathlib import Path

        from sqlalchemy import text

        from database.database import engine

        path = (
            Path(__file__).resolve().parents[1]
            / "migrations/versions/0007_equipment_owner.py"
        )
        spec = importlib.util.spec_from_file_location("m0007", path)
        assert spec and spec.loader
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        def new_equipment(conn: Any, kind: str) -> int:
            return conn.execute(
                text(
                    "INSERT INTO equipment (type, brand, model, temp_controllable) "
                    "VALUES (:t, 'Legacy', 'Row', false) RETURNING id"
                ),
                {"t": kind},
            ).scalar_one()

        def setup_for(conn: Any, owner: str, grinder: int, machine: int) -> None:
            conn.execute(
                text(
                    "INSERT INTO brew_setups (owner, name, grinder_id, machine_id) "
                    "VALUES (:o, 'Legacy', :g, :m)"
                ),
                {"o": owner, "g": grinder, "m": machine},
            )

        with engine.connect() as conn, conn.begin() as tx:
            solo_g = new_equipment(conn, "grinder")
            both_m = new_equipment(conn, "espresso_machine")
            unused = new_equipment(conn, "grinder")
            other_g = new_equipment(conn, "grinder")
            setup_for(conn, "alice", solo_g, both_m)
            setup_for(conn, "bob", other_g, both_m)

            conn.execute(text(migration.BACKFILL_SQL))

            owners: dict[int, str | None] = dict(
                conn.execute(
                    text("SELECT id, owner FROM equipment WHERE id = ANY(:ids)"),
                    {"ids": [solo_g, both_m, unused, other_g]},
                )
                .tuples()
                .all()
            )
            tx.rollback()

        self.assertEqual(owners[solo_g], "alice")
        self.assertEqual(owners[other_g], "bob")
        self.assertIsNone(owners[both_m], "used by two people: shared")
        self.assertIsNone(owners[unused], "used by nobody: shared")


class TestOwnershipOfDerivedRows(FlowTestCase):
    def test_a_shot_cannot_borrow_another_users_recommendation(self) -> None:
        """Regression: the id was trusted, and the history then showed a
        stranger's suggested grind next to your shot."""
        self.make_setup()
        self.log_shot(self.scan()["coffee_data"])
        bean_id = self.only_coffee()["bean_id"]
        theirs = self.ok(
            self.api.post("/api/recommendation", json={"bean_id": bean_id})
        )
        foreign_id = theirs["recommendation_id"]
        self.assertIsNotNone(foreign_id)

        me = self.another_user()
        self.make_setup(api=me)
        scan = self.ok(
            me.post("/api/analyze", files={"file": ("bag.png", _png(), "image/png")})
        )
        self.ok(
            me.post(
                "/api/feedback",
                json={
                    "coffee_data": scan["coffee_data"],
                    "actual_grind": "21",
                    "recommendation_id": foreign_id,
                },
            )
        )
        my_bean = self.only_coffee(api=me)["bean_id"]
        shot = self.ok(me.get(f"/api/beans/{my_bean}/shots"))["shots"][0]
        self.assertIsNone(shot["suggested_grind_clicks"])

        from database.database import SessionLocal
        from database.models import DialInLog

        with SessionLocal() as db:
            row = db.query(DialInLog).filter(DialInLog.owner == me.owner).one()
            self.assertIsNone(row.recommendation_id)

    def test_a_shot_cannot_land_on_another_users_coffee(self) -> None:
        """An explicit bean_id from someone else's library is ignored: the
        shot creates (or matches) a coffee in the caller's own library."""
        self.make_setup()
        self.log_shot(self.scan()["coffee_data"])
        theirs = self.only_coffee()
        bean_id = theirs["bean_id"]
        shots_before = len(
            self.ok(self.api.get(f"/api/beans/{bean_id}/shots"))["shots"]
        )

        me = self.another_user()
        self.make_setup(api=me)
        self.ok(
            me.post(
                "/api/feedback",
                json={
                    "coffee_data": {
                        "bean_id": bean_id,
                        "name": "Someone Else Entirely",
                        "roaster": "Other",
                    },
                    "actual_grind": "21",
                },
            )
        )

        after = self.ok(self.api.get(f"/api/beans/{bean_id}/shots"))["shots"]
        self.assertEqual(len(after), shots_before)
        mine = self.only_coffee(api=me)
        self.assertNotEqual(mine["bean_id"], bean_id)
        self.assertEqual(mine["bean_name"], "Someone Else Entirely")

    def test_editing_the_roast_level_updates_what_the_engine_reads(self) -> None:
        self.make_setup()
        fields = {
            "roaster": "Hand",
            "name": "Relabelled",
            "origin": "Kenya",
            "process": "Washed",
        }
        bean_id = self.ok(
            self.api.post("/api/logs/manual", json={**fields, "roast_level": "Light"})
        )["bean_id"]
        self.ok(
            self.api.put(f"/api/logs/{bean_id}", json={**fields, "roast_level": "Dark"})
        )

        from database.database import SessionLocal
        from database.models import Bean

        with SessionLocal() as db:
            bean = db.get(Bean, bean_id)
            assert bean is not None
            self.assertEqual(bean.roast_level_ord, 5)


class TestShotHistory(FlowTestCase):
    def test_a_dark_coffee_aims_a_second_shorter_everywhere(self) -> None:
        """docs/science.md#roast-time-modifier: recipe and history agree."""
        self.make_setup()
        bean_id = self.ok(
            self.api.post(
                "/api/logs/manual",
                json={
                    "roaster": "Hand",
                    "name": "Dark",
                    "origin": "Brazil",
                    "process": "Natural",
                    "roast_level": "Dark",
                },
            )
        )["bean_id"]

        body = self.ok(self.api.post("/api/recommendation", json={"bean_id": bean_id}))
        self.assertEqual(body["recipe"]["target_time_lo_s"], 24.0)
        self.assertEqual(body["recipe"]["target_time_s"], 29.0)
        self.assertEqual(body["recipe"]["band_time_lo_s"], 24.0)
        self.assertEqual(body["recipe"]["band_time_hi_s"], 29.0)
        self.assertIsNone(body["recipe"]["proven_time_s"])
        band = self.ok(self.api.get(f"/api/beans/{bean_id}/shots"))["target"]
        self.assertEqual((band["time_lo"], band["time_hi"]), (24.0, 29.0))

    def test_the_direction_of_a_change_follows_the_grinders_dial(self) -> None:
        """A bigger number is finer on a higher-is-finer grinder."""
        grinder = self.ok(
            self.api.post(
                "/api/equipment/library",
                json={
                    "type": "grinder",
                    "brand": "Reverse",
                    "model": "Dial",
                    "finer_direction": "higher_is_finer",
                },
            )
        )["equipment"]
        machine = self.ok(
            self.api.post(
                "/api/equipment/library",
                json={"type": "espresso_machine", "brand": "Test", "model": "M"},
            )
        )["equipment"]
        self.choose(grinder, machine)

        scan = self.scan()
        self.log_shot(scan["coffee_data"], actual_grind="20")
        bean_id = self.only_coffee()["bean_id"]
        self.log_shot({**scan["coffee_data"], "bean_id": bean_id}, actual_grind="22")

        latest = self.ok(self.api.get(f"/api/beans/{bean_id}/shots"))["shots"][0]
        self.assertEqual(latest["delta_clicks"], 2.0)
        self.assertEqual(latest["direction"], "finer")


class TestFirstShotWithoutADial(FlowTestCase):
    def _setup(self, grinder_fields: dict[str, Any]) -> None:
        grinder = self.ok(
            self.api.post(
                "/api/equipment/library",
                json={
                    "type": "grinder",
                    "brand": "Bare",
                    "model": "G",
                    **grinder_fields,
                },
            )
        )["equipment"]
        machine = self.ok(
            self.api.post(
                "/api/equipment/library",
                json={"type": "espresso_machine", "brand": "Bare", "model": "M"},
            )
        )["equipment"]
        self.choose(grinder, machine)

    def test_an_unmeasured_grinder_gets_instructions_not_a_number(self) -> None:
        """Even with a known range: its middle is far too coarse for espresso."""
        self._setup({"grind_min_clicks": 0, "grind_max_clicks": 120})
        body = self.scan()
        self.assertIsNone(body["recipe"]["grind_clicks"])
        protocol = body["protocol"]
        self.assertIn("microns per click", protocol)
        self.assertNotIn("middle of its range", protocol)
        self.assertIn("18.5 g in to 37 g out", protocol)


class TestUnclassifiedShots(DatabaseTestCase):
    def test_a_shot_nobody_classified_is_kept_out_of_calibration(self) -> None:
        from sqlalchemy import text

        from database.database import engine

        with engine.connect() as conn:
            default = conn.execute(
                text(
                    "SELECT column_default FROM information_schema.columns "
                    "WHERE table_name = 'dial_in_logs' AND column_name = 'data_quality'"
                )
            ).scalar_one()
        self.assertIn("partial", default)

        from database.models import DialInLog

        self.assertEqual(DialInLog.__table__.c.data_quality.default.arg, "partial")


class TestLegacyClients(FlowTestCase):
    def test_a_cached_client_that_still_sends_the_old_prose_can_log_a_shot(
        self,
    ) -> None:
        """The field is gone, but a stale PWA may send it for a while."""
        self.make_setup()
        scan = self.scan()
        self.assertNotIn("recommendation", scan)
        self.log_shot(scan["coffee_data"], recommendation="old prose")
        self.assertEqual(self.only_coffee()["logs_count"], 1)

    def test_stale_client_fields_are_ignored(self) -> None:
        """A cached PWA may still send water in."""
        self.make_setup()
        scan = self.scan()
        self.log_shot(scan["coffee_data"], water_g=250.0)
        self.assertEqual(self.only_coffee()["logs_count"], 1)

    def test_settings_carry_only_what_the_engine_reads(self) -> None:
        self.assertEqual(set(self.ok(self.api.get("/api/settings"))), {"dose_g"})
        response = self.api.put("/api/settings/grind-offset", json={"offset_clicks": 1})
        self.assertIn(response.status_code, (404, 405))


class TestRestructuredRoutes(FlowTestCase):
    def test_a_first_shot_returns_the_new_coffees_id(self) -> None:
        """So the app can show the bag's history straight after its first shot."""
        self.make_setup()
        scan = self.scan()
        self.assertNotIn("bean_id", scan["coffee_data"], "a new bag has no row yet")
        body = {"coffee_data": scan["coffee_data"], "actual_grind": "20"}
        saved = self.ok(self.api.post("/api/feedback", json=body))
        self.assertEqual(saved["bean_id"], self.only_coffee()["bean_id"])

        # Scanning the same bag again recognises it.
        self.assertEqual(self.scan()["coffee_data"]["bean_id"], saved["bean_id"])

    def test_a_sparse_coffee_comes_back_as_it_was_sent(self) -> None:
        """The response model fills in no absent keys and drops no unknown ones."""
        self.make_setup()
        sent = {"name": "Kochere", "varietal": "Heirloom"}
        body = self.ok(self.api.post("/api/recommendation", json={"coffee_data": sent}))
        self.assertEqual(
            set(body["coffee_data"]),
            {"name", "varietal", "preferred_dose_g", "dose_from_roast"},
        )
        self.assertEqual(body["coffee_data"]["varietal"], "Heirloom")

    def test_an_unknown_equipment_type_is_refused_by_the_schema(self) -> None:
        response = self.api.post(
            "/api/equipment/library",
            json={"type": "kettle", "brand": "x", "model": "y"},
        )
        self.assertEqual(response.status_code, 422)


class TestPhotoOwnership(FlowTestCase):
    def test_only_the_owner_can_open_a_photo(self) -> None:
        self.make_setup()
        url = f"/api/log-images/{self.scan()['coffee_data']['image_name']}"
        mine = self.api.get(url)
        self.assertEqual(mine.status_code, 200)
        # Asked for again each time, so none is shown after signing out.
        self.assertEqual(mine.headers["cache-control"], "private, no-cache")
        self.assertEqual(self.another_user().get(url).status_code, 404)

    def test_a_shot_cannot_claim_another_users_photo(self) -> None:
        self.make_setup()
        name = self.scan()["coffee_data"]["image_name"]
        other = self.another_user()
        self.make_setup(other)
        self.ok(
            other.post(
                "/api/feedback",
                json={"coffee_data": dict(_COFFEE), "image_name": name},
            )
        )
        self.assertIsNone(self.only_coffee(other)["latest_log"]["image_name"])

    def test_a_photo_nobody_could_be_recorded_for_is_not_kept(self) -> None:
        """Otherwise it could never be found again to delete."""
        self.make_setup()
        with (
            patch("core.routes.recipe.record_upload", side_effect=RuntimeError),
            patch("core.routes.recipe.uploads_dir") as folder,
            tempfile.TemporaryDirectory() as empty,
        ):
            folder.return_value = Path(empty)
            body = self.scan()
            self.assertEqual(list(Path(empty).iterdir()), [])
        self.assertIsNone(body["coffee_data"].get("image_name"))
