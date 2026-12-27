"""What a slip of the finger, a dropped connection or a bad photo must not do."""

from __future__ import annotations

import io
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import patch

from PIL import Image

from _db import AccountsTestCase
from test_api_flows import FlowTestCase

_GRINDER = {"type": "grinder", "brand": "Test", "model": "Dial"}
_MACHINE = {"type": "espresso_machine", "brand": "Test", "model": "Box"}


def _photo(width: int = 40, height: int = 30, **save: Any) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), (120, 80, 40)).save(out, "JPEG", **save)
    return out.getvalue()


class TestBagsThatCannotBeRead(FlowTestCase):
    def reading(self, result: Any) -> Any:
        """Scan once, with the model answering (or failing with) ``result``."""
        with patch("core.routes.recipe.analyze_coffee_bag", side_effect=[result]):
            return self.api.post(
                "/api/analyze", files={"file": ("bag.jpg", _photo(), "image/jpeg")}
            )

    def read(self, **fields: Any) -> dict[str, Any]:
        blank = dict.fromkeys(
            ("roaster", "name", "origin", "process", "roast_level", "roast_date")
        )
        return {**blank, **fields}

    def test_the_reason_goes_to_the_log_and_not_to_the_screen(self) -> None:
        from ai.vision import VisionError

        self.make_setup()
        with self.assertLogs("wcda.routes", "WARNING") as log:
            refused = self.reading(VisionError("some-model: 429 projects/123456"))
        self.assertEqual(refused.status_code, 422)
        self.assertNotIn("some-model", refused.text)
        self.assertNotIn("123456", refused.text)
        self.assertIn("by hand", refused.json()["detail"])
        self.assertIn("123456", "\n".join(log.output))

    def test_a_photo_of_something_else_is_not_a_coffee(self) -> None:
        self.make_setup()
        refused = self.reading(self.read(origin="Brazil"))
        self.assertEqual(refused.status_code, 422)
        self.assertIn("name", refused.json()["detail"])

    def test_a_name_the_model_calls_unknown_is_no_name(self) -> None:
        self.make_setup()
        refused = self.reading(self.read(roaster="unknown", name="Unknown"))
        self.assertEqual(refused.status_code, 422, refused.text)

    def test_names_in_another_alphabet_are_told_apart(self) -> None:
        self.make_setup()
        first = self.ok(self.reading(self.read(roaster="Roaster", name="Эфиопия")))
        self.log_shot(first["coffee_data"])
        other = self.ok(self.reading(self.read(roaster="Roaster", name="Колумбия")))
        self.assertIsNone(other["library_match"])
        again = self.ok(self.reading(self.read(roaster="Roaster", name="ЭФИОПИЯ")))
        self.assertIsNotNone(again["library_match"])

    def test_two_bags_without_a_readable_name_stay_two_coffees(self) -> None:
        self.make_setup()
        first = self.ok(self.reading(self.read(roaster="Casino")))
        self.log_shot(first["coffee_data"])
        second = self.ok(self.reading(self.read(roaster="Casino")))
        self.assertIsNone(second["library_match"])

    def test_no_database_connection_waits_for_the_model(self) -> None:
        from database.database import engine

        self.make_setup()
        held: list[int] = []

        def slow(_photo: bytes) -> dict[str, Any]:
            held.append(engine.pool.checkedout())  # type: ignore[attr-defined]
            return self.read(roaster="Casino", name="House")

        with patch("core.routes.recipe.analyze_coffee_bag", slow):
            self.ok(
                self.api.post(
                    "/api/analyze", files={"file": ("bag.jpg", _photo(), "image/jpeg")}
                )
            )
        self.assertEqual(held, [0])

    def test_the_kept_photo_is_small_and_says_nothing_about_the_phone(self) -> None:
        exif = Image.Exif()
        exif[0x010F] = "SecretPhone"
        self.make_setup()
        scan = self.ok(
            self.api.post(
                "/api/analyze",
                files={"file": ("bag.png", _photo(4000, 3000, exif=exif), "image/png")},
            )
        )
        name = scan["coffee_data"]["image_name"]
        kept = self.api.get(f"/api/log-images/{name}")
        self.assertEqual(kept.headers["content-type"], "image/jpeg")
        self.assertNotIn(b"SecretPhone", kept.content)
        with Image.open(io.BytesIO(kept.content)) as picture:
            self.assertEqual(max(picture.size), 2000)


class TestNumbersThatCannotBe(FlowTestCase):
    def test_gear_with_impossible_numbers_is_refused(self) -> None:
        for impossible in (
            {**_GRINDER, "grind_step_clicks": 0},
            {**_GRINDER, "grind_step_clicks": -1},
            {**_GRINDER, "grind_um_per_click": 0},
            {**_GRINDER, "grind_min_clicks": 60, "grind_max_clicks": 1},
            {**_GRINDER, "grind_max_clicks": 100000},
            {**_MACHINE, "basket_size_g": 0},
            {**_MACHINE, "basket_size_g": 18000},
            {**_MACHINE, "temp_min_c": 96, "temp_max_c": 90},
            {**_MACHINE, "temp_max_c": 200},
        ):
            with self.subTest(impossible):
                refused = self.api.post("/api/equipment/library", json=impossible)
                self.assertEqual(refused.status_code, 422, refused.text)

    def test_shots_with_impossible_numbers_are_refused(self) -> None:
        self.make_setup()
        coffee = self.scan()["coffee_data"]
        for field, value in (
            ("dose_g", 0),
            ("dose_g", 1800),
            ("dose_g", float("nan")),
            ("yield_g", float("inf")),
            ("yield_g", -1),
            ("time_s", 1e12),
            ("brew_temp_c", 1000),
            ("preinfusion_s", 5000),
            ("pause_s", 5000),
            ("actual_grind", "100000"),
        ):
            with self.subTest(field=field, value=value):
                refused = self.api.post(
                    "/api/feedback",
                    content=json.dumps({"coffee_data": coffee, field: value}),
                )
                self.assertEqual(refused.status_code, 422, refused.text)
        self.assertEqual(self.ok(self.api.get("/api/logs"))["entries"], [])

    def test_a_coffee_added_by_hand_has_the_same_limits(self) -> None:
        self.make_setup()
        coffee = dict.fromkeys(
            ("roaster", "name", "origin", "process", "roast_level"), "X"
        )
        for field, value in (
            ("dose_g", 1e9),
            ("time_s", 1e12),
            ("grind_setting", "100000 clicks"),
        ):
            with self.subTest(field):
                refused = self.api.post(
                    "/api/logs/manual", json={**coffee, "log": {field: value}}
                )
                self.assertEqual(refused.status_code, 422, refused.text)


class TestASaveWhoseAnswerWasLost(FlowTestCase):
    def shots(self) -> int:
        return int(self.only_coffee()["logs_count"])

    def test_sending_the_same_shot_again_does_not_store_it_twice(self) -> None:
        self.make_setup()
        scan = self.scan()
        shot = {"recommendation_id": scan["recommendation_id"]}
        self.log_shot(scan["coffee_data"], **shot)
        self.log_shot(scan["coffee_data"], **shot)
        self.assertEqual(self.shots(), 1)

    def test_two_copies_at_the_same_moment_are_stored_once(self) -> None:
        from core import shots

        self.make_setup()
        scan = self.scan()
        find = shots._bean_for_shot  # pyright: ignore[reportPrivateUsage] -- slowed down

        def slow(*args: Any) -> Any:
            time.sleep(0.5)
            return find(*args)

        def save(_: int) -> None:
            self.log_shot(
                scan["coffee_data"], recommendation_id=scan["recommendation_id"]
            )

        with (
            patch.object(shots, "_bean_for_shot", slow),
            ThreadPoolExecutor(2) as phones,
        ):
            list(phones.map(save, range(2)))
        self.assertEqual(self.shots(), 1)

    def test_the_ai_is_not_asked_again_after_seeing_the_shot(self) -> None:
        self.make_setup()
        scan = self.scan()
        shot = {"recommendation_id": scan["recommendation_id"]}
        with (
            patch.dict(os.environ, {"WCDA_AI_SUGGESTION": "1"}),
            patch("core.routes.recipe.record_unseen_suggestion") as ask,
        ):
            self.log_shot(scan["coffee_data"], **shot)
            self.log_shot(scan["coffee_data"], **shot)
        self.assertEqual(ask.call_count, 1)

    def test_a_shot_that_came_out_otherwise_is_another_shot(self) -> None:
        self.make_setup()
        scan = self.scan()
        shot = {"recommendation_id": scan["recommendation_id"]}
        self.log_shot(scan["coffee_data"], **shot)
        self.log_shot(scan["coffee_data"], **shot, yield_g=40.0)
        self.assertEqual(self.shots(), 2)

    def test_without_a_recipe_nothing_says_it_is_the_same_one(self) -> None:
        self.make_setup()
        coffee = self.scan()["coffee_data"]
        self.log_shot(coffee)
        self.log_shot(coffee)
        self.assertEqual(self.shots(), 2)


class TestAnswersAreNotKept(AccountsTestCase):
    def test_no_cache_keeps_what_the_api_said(self) -> None:
        browser = self.sign_in()
        self.assertEqual(
            browser.get("/api/whoami").headers["cache-control"], "no-store"
        )

    def test_forms_cannot_be_sent_elsewhere(self) -> None:
        policy = self.browser().get("/").headers["content-security-policy"]
        self.assertIn("form-action 'self'", policy)
