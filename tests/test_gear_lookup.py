"""The queue behind "Look up the details": who may ask, and what comes back."""

from __future__ import annotations

import os
import time
from contextlib import ExitStack
from typing import Any
from unittest.mock import patch

from sqlalchemy import text

from _db import AccountsTestCase, DatabaseTestCase
from ai.gear_specs import SpecAnswer
from ai.web_tools import LookupUnavailable
from core import gear_lookup
from core.gear_lookup import (
    DAILY_LIMIT,
    QUEUE_LIMIT,
    requeue_unfinished,
    run_next,
    start_gear_lookups,
)
from database.database import SessionLocal

_FOUND = {
    "grind_um_per_click": SpecAnswer(8.0, "https://maker.com/x", single_source=False),
    "burr_type": SpecAnswer("conical", "https://shop.com/y", single_source=True),
}
_ON = {
    "WCDA_GEAR_LOOKUP": "1",
    "WCDA_SEARXNG_URL": "http://searxng.invalid",
    "WCDA_OLLAMA_URL": "http://ollama.invalid",
}


class GearLookupTestCase(DatabaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.sql("DELETE FROM gear_lookups")
        self._patches = ExitStack()
        self._patches.enter_context(patch.dict(os.environ, _ON))
        self._patches.enter_context(patch.object(gear_lookup, "prepare_model"))
        self.release = self._patches.enter_context(
            patch.object(gear_lookup, "release_model")
        )
        self.search = self._patches.enter_context(
            patch.object(gear_lookup, "look_up_gear", return_value=dict(_FOUND))
        )

    def tearDown(self) -> None:
        self._patches.close()
        self.sql("DELETE FROM gear_lookups")
        super().tearDown()

    def sql(self, statement: str, **values: Any) -> None:
        with SessionLocal() as db:
            db.execute(text(statement), values)
            db.commit()

    def rows(self, query: str) -> list[Any]:
        with SessionLocal() as db:
            return [tuple(row) for row in db.execute(text(query))]

    def ask(
        self, model: str = "J-Ultra", brand: str = "1Zpresso", api: Any = None
    ) -> Any:
        return (api or self.api).post(
            "/api/gear/lookup",
            json={"type": "grinder", "brand": brand, "model": model},
        )


class TestTheQueue(GearLookupTestCase):
    def test_a_search_is_queued_then_answered(self) -> None:
        count = "SELECT count(*) FROM equipment"
        before = self.rows(count)
        asked = self.ok(self.ask())
        self.assertEqual((asked["status"], asked["ahead"]), ("queued", 0))
        self.assertEqual(asked["values"], [])
        self.assertEqual(self.ok(self.ask("K-Max"))["ahead"], 1)

        self.assertTrue(run_next())
        self.search.assert_called_once_with("grinder", "1Zpresso", "J-Ultra")
        done = self.ok(self.api.get(f"/api/gear/lookup/{asked['id']}"))
        self.assertEqual(done["status"], "done")
        self.assertEqual(
            done["values"],
            [
                {
                    "field": "grind_um_per_click",
                    "value": 8.0,
                    "source_url": "https://maker.com/x",
                    "single_source": False,
                },
                {
                    "field": "burr_type",
                    "value": "conical",
                    "source_url": "https://shop.com/y",
                    "single_source": True,
                },
            ],
        )
        self.assertEqual(self.rows(count), before, "a search saves no equipment")

    def test_an_empty_queue_is_nothing_to_do(self) -> None:
        self.assertFalse(run_next())

    def test_spelling_does_not_make_it_another_search(self) -> None:
        first = self.ok(self.ask("Mignon Specialita", "Eureka"))
        again = self.ok(self.ask(" mignon  specialità", "EUREKA"))
        self.assertEqual(first["id"], again["id"])

    def test_a_plus_makes_it_another_search(self) -> None:
        self.assertNotEqual(self.ok(self.ask("K"))["id"], self.ok(self.ask("K+"))["id"])

    def test_a_result_is_there_at_once_for_the_next_person(self) -> None:
        self.ok(self.ask())
        run_next()
        friend = self.another_user()
        answer = self.ok(self.ask(api=friend))
        for _ in range(DAILY_LIMIT):
            self.ok(self.ask(api=friend))
        self.assertEqual(answer["status"], "done")
        self.assertNotIn(self.api.owner, str(answer))
        self.assertEqual(self.ok(self.ask("Other", api=friend))["status"], "queued")

    def test_one_person_has_a_daily_limit(self) -> None:
        for n in range(DAILY_LIMIT):
            self.ok(self.ask(f"Model {n}"))
        self.assertEqual(self.ask("One more").status_code, 429)
        self.ok(self.ask("One more", api=self.another_user()))
        self.sql("UPDATE gear_lookups SET created_at = now() - interval '25 hours'")
        self.ok(self.ask("One more"))

    def test_the_queue_has_an_end(self) -> None:
        for n in range(QUEUE_LIMIT):
            self.ok(self.ask(f"Model {n}", api=self.another_user()))
        refused = self.ask("One more")
        self.assertEqual(refused.status_code, 429)
        self.assertIn("busy", refused.json()["detail"])

    def test_a_fruitless_search_waits_a_day(self) -> None:
        self.search.return_value = {}
        asked = self.ok(self.ask())
        run_next()
        self.assertEqual(self.ok(self.ask())["status"], "done")
        self.sql("UPDATE gear_lookups SET finished_at = now() - interval '25 hours'")
        again = self.ok(self.ask())
        self.assertEqual((again["id"], again["status"]), (asked["id"], "queued"))

    def test_a_result_never_goes_stale(self) -> None:
        self.ok(self.ask())
        run_next()
        self.sql("UPDATE gear_lookups SET finished_at = now() - interval '90 days'")
        self.assertEqual(self.ok(self.ask())["status"], "done")

    def test_a_failure_can_be_tried_again_after_an_hour(self) -> None:
        for error in (LookupUnavailable("refused"), RuntimeError("a bug")):
            with self.subTest(error=error):
                self.sql("DELETE FROM gear_lookups")
                self.search.side_effect = error
                self.ok(self.ask())
                self.assertTrue(run_next(), "the thread goes on")
                self.assertEqual(self.ok(self.ask())["status"], "failed")
                self.sql(
                    "UPDATE gear_lookups SET finished_at = now() - interval '2 hours'"
                )
                self.assertEqual(self.ok(self.ask())["status"], "queued")

    def test_a_restart_picks_up_what_was_running(self) -> None:
        asked = self.ok(self.ask())
        self.sql("UPDATE gear_lookups SET status = 'running'")
        stop = start_gear_lookups()
        assert stop is not None
        try:
            url = f"/api/gear/lookup/{asked['id']}"
            for _ in range(50):
                if self.ok(self.api.get(url))["status"] == "done":
                    break
                time.sleep(0.1)
            self.assertEqual(self.ok(self.api.get(url))["status"], "done")
        finally:
            stop.set()

    def test_a_search_that_keeps_stopping_the_app_is_given_up(self) -> None:
        asked = self.ok(self.ask())
        for _ in range(gear_lookup.MAX_ATTEMPTS):
            self.search.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                run_next()
            requeue_unfinished()
        self.assertFalse(run_next(), "not a third time")
        url = f"/api/gear/lookup/{asked['id']}"
        self.assertEqual(self.ok(self.api.get(url))["status"], "failed")

        self.search.side_effect = None
        self.sql("UPDATE gear_lookups SET finished_at = now() - interval '2 hours'")
        self.assertEqual(self.ok(self.ask())["status"], "queued")
        self.assertTrue(run_next(), "asked again, it starts from the beginning")
        self.assertEqual(self.ok(self.api.get(url))["status"], "done")

    def test_a_search_left_running_is_taken_up_without_a_restart(self) -> None:
        with patch.object(gear_lookup, "_IDLE_S", 0.1):
            stop = start_gear_lookups()
            assert stop is not None
            try:
                time.sleep(0.3)
                # What a database outage at the wrong moment leaves behind.
                self.sql(
                    "INSERT INTO gear_lookups (kind, brand_key, model_key, brand,"
                    " model, status, attempts, created_at) VALUES ('grinder', 'a',"
                    " 'b', 'A', 'B', 'running', 1, now())"
                )
                for _ in range(50):
                    if self.rows("SELECT status FROM gear_lookups") == [("done",)]:
                        break
                    time.sleep(0.1)
            finally:
                stop.set()
        self.assertEqual(self.rows("SELECT status FROM gear_lookups"), [("done",)])

    def test_a_dead_model_fails_the_search_and_frees_the_queue(self) -> None:
        with patch.object(
            gear_lookup, "prepare_model", side_effect=LookupUnavailable("down")
        ):
            self.ok(self.ask())
            self.assertTrue(run_next())
        self.assertEqual(self.ok(self.ask())["status"], "failed")


class TestAsking(GearLookupTestCase):
    def test_it_is_absent_unless_switched_on(self) -> None:
        self.assertTrue(self.ok(self.api.get("/api/gear"))["can_look_up"])
        with patch.dict(os.environ, {"WCDA_GEAR_LOOKUP": ""}):
            self.assertFalse(self.ok(self.api.get("/api/gear"))["can_look_up"])
            self.assertEqual(self.ask().status_code, 404)
            self.assertIsNone(start_gear_lookups())
        with patch.dict(os.environ, {"WCDA_OLLAMA_URL": ""}):
            self.assertFalse(self.ok(self.api.get("/api/gear"))["can_look_up"])

    def test_a_name_has_to_be_a_name(self) -> None:
        self.assertEqual(self.ask("x" * 81).status_code, 422)
        self.assertEqual(self.ask("").status_code, 422)
        self.assertEqual(self.ask("!!!").status_code, 400)
        # Its letters would be dropped, and the search be for "K".
        self.assertEqual(self.ask("Кофе K").status_code, 400)
        self.ok(self.ask("Specialità"))

    def test_an_unknown_search_is_a_404(self) -> None:
        self.assertEqual(self.api.get("/api/gear/lookup/999999999").status_code, 404)


class TestAccounts(GearLookupTestCase, AccountsTestCase):
    def test_a_search_outlives_the_account_without_its_name(self) -> None:
        browser = self.sign_in()
        self.ok(self.ask(api=browser))
        owner = self.ok(browser.get("/api/whoami"))["owner"]
        from core.account_data import purge_owner

        with SessionLocal() as db:
            purge_owner(db, owner)
            db.commit()
        self.assertEqual(self.rows("SELECT owner FROM gear_lookups"), [(None,)])
