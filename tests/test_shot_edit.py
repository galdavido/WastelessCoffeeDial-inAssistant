"""Correcting a shot after it was logged, and shots that choked."""

from __future__ import annotations

import unittest
from typing import Any

from _db import Seeded
from test_api_flows import FlowTestCase


class ShotTestCase(FlowTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.make_setup()
        self.coffee = self.scan()["coffee_data"]

    @property
    def bean_id(self) -> int:
        return int(self.only_coffee()["bean_id"])

    def pull(self, **fields: Any) -> dict[str, Any]:
        """Log one more shot on the coffee; returns it as the history shows it."""
        self.log_shot(self.coffee, **fields)
        self.coffee["bean_id"] = self.bean_id
        return self.shots()[0]

    def choke(self, grind: str, **fields: Any) -> dict[str, Any]:
        nothing = {"yield_g": None, "time_s": None, "taste_axis": None}
        return self.pull(actual_grind=grind, choked=True, **{**nothing, **fields})

    def shots(self) -> list[dict[str, Any]]:
        url = f"/api/beans/{self.bean_id}/shots"
        shots: list[dict[str, Any]] = self.ok(self.api.get(url))["shots"]
        return shots

    def recipe(self) -> dict[str, Any]:
        body = {"bean_id": self.bean_id}
        recipe: dict[str, Any] = self.ok(
            self.api.post("/api/recommendation", json=body)
        )["recipe"]
        return recipe

    def outcome(self, **fields: Any) -> dict[str, Any]:
        return {
            "yield_g": 36.0,
            "time_s": 28.0,
            "taste_axis": "balanced",
            "astringent": False,
            "rating": None,
            "choked": False,
            **fields,
        }

    def edit(self, shot: dict[str, Any], **fields: Any) -> Any:
        return self.api.put(f"/api/shots/{shot['id']}", json=self.outcome(**fields))


class TestEditingAShot(ShotTestCase):
    def test_every_outcome_can_be_corrected(self) -> None:
        shot = self.pull()
        self.ok(
            self.edit(
                shot,
                yield_g=31.5,
                time_s=33.4,
                taste_axis="bitter",
                astringent=True,
                rating=2,
            )
        )
        after = self.shots()[0]
        self.assertEqual(
            [
                after[key]
                for key in ("yield_g", "time_s", "taste_axis", "astringent", "rating")
            ],
            [31.5, 33, "bitter", True, 2],
        )
        for key in ("id", "created_at", "grind_clicks", "dose_g"):
            self.assertEqual(after[key], shot[key], key)

    def test_taking_the_weight_away_takes_it_out_of_the_grind_maths(self) -> None:
        shot = self.pull()
        self.assertEqual(shot["data_quality"], "measured")
        self.assertNotEqual(self.recipe()["basis"], "prior")

        self.ok(self.edit(shot, yield_g=None))
        self.assertEqual(self.shots()[0]["data_quality"], "partial")
        self.assertEqual(self.recipe()["basis"], "prior")

        self.ok(self.edit(shot, yield_g=34))
        self.assertEqual(self.shots()[0]["data_quality"], "measured")

    def test_an_older_shot_can_be_corrected_too(self) -> None:
        first = self.pull(actual_grind="20")
        self.pull(actual_grind="21")
        self.ok(self.edit(first, rating=5))
        newest, oldest = self.shots()
        self.assertEqual((newest["rating"], oldest["rating"]), (None, 5))

    def test_a_shot_can_turn_out_to_have_choked_and_back(self) -> None:
        shot = self.pull(rating=1)
        self.ok(self.edit(shot, choked=True))
        after = self.shots()[0]
        self.assertTrue(after["choked"])
        for key in ("yield_g", "time_s", "taste_axis", "astringent", "rating"):
            self.assertIsNone(after[key], key)
        self.assertEqual(after["data_quality"], "partial")

        self.ok(self.edit(shot))
        after = self.shots()[0]
        self.assertFalse(after["choked"])
        self.assertEqual(after["data_quality"], "measured")

    def test_a_half_filled_request_is_refused_rather_than_wiping(self) -> None:
        shot = self.pull(rating=4)
        response = self.api.put(f"/api/shots/{shot['id']}", json={"rating": 3})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.shots()[0], shot)

    def test_nonsense_is_refused(self) -> None:
        shot = self.pull()
        for wrong in ({"rating": 6}, {"yield_g": -1}, {"taste_axis": "nice"}):
            self.assertEqual(self.edit(shot, **wrong).status_code, 422, wrong)

    def test_somebody_elses_shot_is_not_there(self) -> None:
        shot = self.pull()
        theirs = Seeded().add_shot()
        for shot_id in (theirs, 2_000_000_000):
            url = f"/api/shots/{shot_id}"
            self.assertEqual(
                self.api.put(url, json=self.outcome()).status_code, 404, shot_id
            )
            self.assertEqual(self.api.delete(url).status_code, 404, shot_id)
        self.assertEqual(self.shots(), [shot])


class TestDeletingAShot(ShotTestCase):
    def test_it_goes_and_the_coffee_stays(self) -> None:
        shot = self.pull()
        self.recipe()
        self.ok(self.api.delete(f"/api/shots/{shot['id']}"))
        self.assertEqual(self.shots(), [])
        self.assertEqual(self.only_coffee()["logs_count"], 0)
        self.assertEqual(self.recipe()["basis"], "prior")

    def test_the_bag_photo_moves_to_a_shot_that_stays(self) -> None:
        first = self.pull()
        photo = self.only_coffee()["latest_log"]["image_url"]
        self.assertIsNotNone(photo)
        del self.coffee["image_name"]  # opened from the library, not scanned
        self.pull()
        self.ok(self.api.delete(f"/api/shots/{first['id']}"))
        self.assertEqual(self.only_coffee()["latest_log"]["image_url"], photo)

    def test_a_newer_bags_photo_is_not_replaced_by_it(self) -> None:
        first = self.pull()
        self.pull(image_name=self.scan()["coffee_data"]["image_name"])
        newer = self.only_coffee()["latest_log"]["image_url"]
        self.ok(self.api.delete(f"/api/shots/{first['id']}"))
        self.assertEqual(self.only_coffee()["latest_log"]["image_url"], newer)


class TestAChokedShot(ShotTestCase):
    def test_it_is_kept_without_an_outcome(self) -> None:
        shot = self.choke("19", yield_g=36.0, time_s=30, rating=1)
        self.assertTrue(shot["choked"])
        self.assertEqual(shot["grind_clicks"], 19.0)
        self.assertEqual(shot["data_quality"], "partial")
        self.assertIsNone(shot["yield_g"])
        self.assertIsNone(shot["time_s"])
        self.assertIsNone(shot["rating"])

    def test_the_next_recipe_is_coarser_and_says_why(self) -> None:
        self.choke("19")
        body = self.ok(
            self.api.post("/api/recommendation", json={"bean_id": self.bean_id})
        )
        self.assertEqual(body["recipe"]["grind_clicks"], 22.0)
        self.assertIn("grind_choked", body["recipe"]["guardrails_hit"])
        self.assertIn("choked at 19", body["rationale"]["why"])

    def test_a_shot_that_ran_later_corrects_within_the_limit(self) -> None:
        self.choke("23")
        # Fast at 25: the correction alone would go to 23.
        self.pull(actual_grind="25", time_s=15, taste_axis="sour")
        recipe = self.recipe()
        self.assertEqual(recipe["grind_clicks"], 24.0)
        self.assertIn("grind_choked", recipe["guardrails_hit"])

    def test_an_unweighed_shot_that_ran_counts_as_running(self) -> None:
        self.choke("19")
        self.pull(actual_grind="19", yield_g=None)
        self.assertNotIn("grind_choked", self.recipe()["guardrails_hit"])

    def test_after_an_unweighed_shot_that_ran_it_stays_there(self) -> None:
        self.choke("19")
        self.pull(actual_grind="21", yield_g=None)
        self.assertEqual(self.recipe()["grind_clicks"], 21.0)

    def test_another_coffee_is_not_held_back(self) -> None:
        self.choke("19")
        body = {"coffee_data": {**self.coffee, "bean_id": None, "name": "Other bag"}}
        recipe = self.ok(self.api.post("/api/recommendation", json=body))["recipe"]
        self.assertNotIn("grind_choked", recipe["guardrails_hit"])

    def test_sent_twice_it_is_stored_once(self) -> None:
        recommendation = self.scan()["recommendation_id"]
        for _ in range(2):
            self.choke("19", recommendation_id=recommendation)
        self.assertEqual(len(self.shots()), 1)

    def test_the_coffee_form_leaves_it_choked_until_it_gets_numbers(self) -> None:
        self.choke("19")
        bean = {
            "roaster": "R",
            "name": "N",
            "origin": "O",
            "process": "Washed",
            "roast_level": "Light",
        }
        url = f"/api/logs/{self.bean_id}"
        form: dict[str, Any] = {"grind_setting": "19", "dose_g": 18.0}
        self.ok(self.api.put(url, json={**bean, "log": form}))
        self.assertTrue(self.shots()[0]["choked"])

        form |= {"yield_g": 36.0, "time_s": 28, "rating": 4}
        self.ok(self.api.put(url, json={**bean, "log": form}))
        after = self.shots()[0]
        self.assertFalse(after["choked"])
        self.assertEqual(after["data_quality"], "measured")


if __name__ == "__main__":
    unittest.main()
