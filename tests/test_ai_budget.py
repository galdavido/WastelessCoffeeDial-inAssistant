"""How much of the AI one person, and everyone together, may use in a day."""

from __future__ import annotations

import os
import unittest
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from _db import AccountsTestCase
from core import ai_budget
from core.ai_budget import EXPLANATIONS_A_DAY, SCANS_A_DAY, allow
from test_api_flows import FlowTestCase

_JPEG = ("bag.jpg", b"\xff\xd8\xff", "image/jpeg")


class TestAllow(unittest.TestCase):
    def setUp(self) -> None:
        mode = patch.dict(
            os.environ, {"WCDA_AUTH_MODE": "accounts", "WCDA_AI_DAILY_CAP": "1000"}
        )
        mode.start()
        self.addCleanup(mode.stop)
        ai_budget.reset()
        self.addCleanup(ai_budget.reset)

    def test_each_person_has_a_day_of_their_own(self) -> None:
        for _ in range(SCANS_A_DAY):
            self.assertTrue(allow("a", "scan"))
        self.assertFalse(allow("a", "scan"))
        self.assertTrue(allow("b", "scan"))
        for _ in range(EXPLANATIONS_A_DAY):
            self.assertTrue(allow("a", "explain"), "counted apart from scans")
        self.assertFalse(allow("a", "explain"))

        tomorrow = datetime.now(UTC) + timedelta(days=1)
        with patch("core.ai_budget.datetime") as clock:
            clock.now.return_value = tomorrow
            self.assertTrue(allow("a", "scan"))

    def test_a_cap_for_everyone_together(self) -> None:
        os.environ["WCDA_AI_DAILY_CAP"] = "3"
        self.assertEqual(
            [allow(who, "scan") for who in "abcd"], [True, True, True, False]
        )
        self.assertFalse(allow("a", "explain"))

    def test_what_was_refused_does_not_use_up_the_cap(self) -> None:
        os.environ["WCDA_AI_DAILY_CAP"] = str(SCANS_A_DAY + 1)
        for _ in range(SCANS_A_DAY + 10):
            allow("a", "scan")
        self.assertTrue(allow("b", "scan"))

    def test_the_other_modes_have_no_limit(self) -> None:
        for mode in ("single", "tailscale"):
            os.environ["WCDA_AUTH_MODE"] = mode
            self.assertTrue(all(allow("a", "scan") for _ in range(SCANS_A_DAY + 5)))


class TestInTheApp(FlowTestCase, AccountsTestCase):
    def setUp(self) -> None:
        super().setUp()
        ai_budget.reset()
        self.addCleanup(ai_budget.reset)

    def test_over_the_limit_a_scan_says_what_to_do_instead(self) -> None:
        browser = self.sign_in()
        self.make_setup(browser)
        with (
            patch("core.ai_budget.SCANS_A_DAY", 1),
            patch("core.routes.recipe.analyze_coffee_bag") as read,
        ):
            read.return_value = {"name": "N", "roaster": "R"}
            self.ok(browser.post("/api/analyze", files={"file": _JPEG}))
            over = browser.post("/api/analyze", files={"file": _JPEG})
        self.assertEqual(over.status_code, 429)
        self.assertIn("by hand", over.json()["detail"])
        self.assertEqual(read.call_count, 1)

    def test_a_scan_still_gives_a_recipe_without_an_explanation_left(self) -> None:
        browser = self.sign_in()
        self.make_setup(browser)
        with (
            patch("core.ai_budget.EXPLANATIONS_A_DAY", 0),
            patch("core.engine.write_rationale") as writer,
        ):
            scan = self.ok(browser.post("/api/analyze", files={"file": _JPEG}))
        writer.assert_not_called()
        self.assertGreater(scan["recipe"]["dose_g"], 0)
        self.assertTrue(scan["rationale"])


if __name__ == "__main__":
    unittest.main()
