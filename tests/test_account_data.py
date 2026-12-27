"""Downloading everything an account has, deleting it, and the daily sweep."""

from __future__ import annotations

import io
import json
import os
import re
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

from _db import AccountsTestCase, Seeded
from core.account_data import owned_models
from core.accounts import owner_for
from core.housekeeping import run_housekeeping, start_housekeeping, sweep_soon
from core.uploads import uploads_dir
from database.database import SessionLocal
from database.models import DialInLog
from test_api_flows import FlowTestCase
from test_bug_reports import a_report, picture


class AccountDataTestCase(FlowTestCase, AccountsTestCase):
    def owner(self, browser: Any) -> str:
        return self.ok(browser.get("/api/whoami"))["owner"]

    def rows(self, owner: str) -> dict[str, int]:
        """How many rows this owner has in each table that has owners."""
        return {
            model.__tablename__: self.sql(
                f"SELECT count(*) FROM {model.__tablename__} WHERE owner = :o", o=owner
            )[0][0]
            for model in owned_models()
        }

    def full_account(self, email: str | None = None) -> tuple[Any, str, Path]:
        """Signed in, with something in every owned table, and a bag photo."""
        browser = self.sign_in(email)
        self.make_setup(browser)
        self.ok(browser.put("/api/settings/dose", json={"dose_g": 17}))
        coffee = self.scan(browser)["coffee_data"]
        self.ok(
            browser.post(
                "/api/feedback", json={"coffee_data": coffee, "actual_grind": "20"}
            )
        )
        with (
            patch.dict(os.environ, {"WCDA_REPORTS_TO": "inbox@example.com"}),
            patch("core.bug_reports.send_report"),
        ):
            self.ok(
                browser.post(
                    "/api/reports",
                    data={"report": json.dumps(a_report())},
                    files=[("screenshots", ("s.jpg", picture(), "image/jpeg"))],
                )
            )
        owner = self.owner(browser)
        self.sql(
            "INSERT INTO gear_lookups "
            "(owner, kind, brand_key, model_key, brand, model, status, created_at) "
            "VALUES (:o, 'grinder', 'x', :o, 'X', 'Y', 'done', now())",
            o=owner,
        )
        empty = [table for table, count in self.rows(owner).items() if not count]
        self.assertEqual(empty, [], "tables this test does not fill")
        folder = uploads_dir()
        assert folder is not None
        photo = folder / coffee["image_name"]
        self.assertTrue(photo.is_file())
        return browser, owner, photo

    def delete_body(self, browser: Any) -> dict[str, str]:
        self.age_codes(2)
        sent = self.ok(browser.post("/api/account/delete-code"))
        self.assertEqual(self.mail[-1][2], "delete")
        return {**sent, "code": self.mail[-1][1]}

    def delete(self, browser: Any, body: dict[str, str]) -> Any:
        return browser.request("DELETE", "/api/account", json=body)


class TestExport(AccountDataTestCase):
    def download(self, browser: Any) -> zipfile.ZipFile:
        response = browser.get("/api/account/export")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/zip")
        self.assertIn("barista-ai-data.zip", response.headers["content-disposition"])
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        self.assertIsNone(archive.testzip())
        return archive

    def test_it_has_everything_of_yours_and_nothing_of_anyone_elses(self) -> None:
        email = self.new_email()
        mine, owner, photo = self.full_account(email)
        _, _, other_photo = self.full_account()

        archive = self.download(mine)
        data = json.loads(archive.read("data.json"))
        self.assertEqual(data["account"]["email"], email)
        self.assertEqual(
            {table: len(data[table]) for table in self.rows(owner)}, self.rows(owner)
        )
        for table in self.rows(owner):
            self.assertEqual({row["owner"] for row in data[table]}, {owner})
        self.assertEqual(data["dial_in_logs"][0]["grind_clicks"], 20)

        self.assertEqual(archive.read(f"photos/{photo.name}"), photo.read_bytes())
        self.assertNotIn(f"photos/{other_photo.name}", archive.namelist())
        screenshots = [n for n in archive.namelist() if n.startswith("reports/")]
        self.assertEqual(screenshots, [f"reports/{data['bug_reports'][0]['id']}-1.jpg"])
        self.assertTrue(archive.read(screenshots[0]).startswith(b"\xff\xd8"))

    def test_a_photo_missing_on_disk_does_not_spoil_it(self) -> None:
        browser, _, photo = self.full_account()
        photo.unlink()
        names = self.download(browser).namelist()
        self.assertEqual([n for n in names if n.startswith("photos/")], [])
        self.assertIn("data.json", names)

    def test_it_needs_a_sign_in(self) -> None:
        response = self.browser().get("/api/account/export")
        self.assertEqual(response.status_code, 401)


class TestDeletion(AccountDataTestCase):
    def test_nothing_of_yours_is_left_and_nobody_else_is_touched(self) -> None:
        email = self.new_email()
        mine, owner, photo = self.full_account(email)
        second_phone = self.sign_in(email)
        theirs, their_owner, their_photo = self.full_account()
        before = self.rows(their_owner)
        pictures = "SELECT count(*) FROM bug_report_images"
        had = self.sql(pictures)[0][0]

        response = self.delete(mine, self.delete_body(mine))
        self.ok(response)
        self.assertIn('__Host-wcda_session="";', response.headers["set-cookie"])

        self.assertEqual(set(self.rows(owner).values()), {0})
        self.assertEqual(self.sql(pictures)[0][0], had - 1)
        self.assertFalse(photo.exists())
        for table in ("accounts", "auth_challenges"):
            left = self.sql(f"SELECT email FROM {table} WHERE email = :e", e=email)
            self.assertEqual(left, [], table)
        for browser in (mine, second_phone):
            self.assertEqual(browser.get("/api/logs").status_code, 401)

        self.assertEqual(self.rows(their_owner), before)
        self.assertTrue(their_photo.is_file())
        self.ok(theirs.get("/api/logs"))

        again = self.sign_in(email)
        self.assertNotEqual(self.owner(again), owner)
        self.assertEqual(self.ok(again.get("/api/logs"))["entries"], [])

    def test_deleting_does_not_reset_the_sending_limits(self) -> None:
        """Or signing up and deleting in a loop could mail without end."""
        email = self.new_email()
        browser = self.sign_in(email)
        body = self.delete_body(browser)
        self.age_codes(2)
        # A sign-in code still in the inbox must not bring the account back.
        pending = self.ok(self.browser().post("/api/auth/code", json={"email": email}))
        pending["code"] = self.mail[-1][1]
        count = "SELECT count(*) FROM auth_challenges"
        before = self.sql(count)
        self.ok(self.delete(browser, body))
        self.assertEqual(self.sql(count), before)
        again = self.browser().post("/api/auth/code", json={"email": email})
        self.assertEqual(again.status_code, 429)
        used = self.browser().post("/api/auth/verify", json=pending)
        self.assertEqual(used.status_code, 400)

    def test_a_shot_being_saved_meanwhile_does_not_stop_it(self) -> None:
        browser, owner, _ = self.full_account()
        body = self.delete_body(browser)
        with SessionLocal() as other_device, ThreadPoolExecutor(1) as pool:
            shot = other_device.query(DialInLog).filter_by(owner=owner).one()
            copy = {
                column.key: getattr(shot, column.key)
                for column in DialInLog.__table__.columns
                if column.key != "id"
            }
            other_device.add(DialInLog(**copy))
            other_device.flush()
            deletion = pool.submit(self.delete, browser, body)
            time.sleep(0.5)
            other_device.commit()
            self.ok(deletion.result(timeout=20))
        self.assertEqual(set(self.rows(owner).values()), {0})
        # What is saved later still is swept up within minutes, not a day.
        self.sweep_soon.assert_called_once_with()

    def test_only_a_fresh_delete_code_of_your_own_will_do(self) -> None:
        email = self.new_email()
        mine, owner, _ = self.full_account(email)
        before = self.rows(owner)
        other = self.sign_in()

        self.age_codes(2)
        sent = self.ok(mine.post("/api/auth/code", json={"email": email}))
        sign_in_code = {**sent, "code": self.mail[-1][1]}
        wrong_code = {**self.delete_body(mine), "code": "nope"}
        for body in (sign_in_code, wrong_code, self.delete_body(other)):
            with self.subTest(body=body):
                self.assertEqual(self.delete(mine, body).status_code, 400)
        self.assertEqual(self.rows(owner), before)
        self.ok(mine.get("/api/logs"))

    def test_a_failure_halfway_deletes_nothing(self) -> None:
        mine, owner, photo = self.full_account()
        before = self.rows(owner)
        body = self.delete_body(mine)
        # The account row goes last, after everything the owner had.
        with patch("core.account_data.delete_account_row", side_effect=RuntimeError):
            self.assertEqual(self.delete(mine, body).status_code, 500)
        self.assertEqual(self.rows(owner), before)
        self.assertTrue(photo.is_file())
        self.ok(mine.get("/api/logs"))

    def test_the_other_modes_cannot_reach_any_of_it(self) -> None:
        for mode in ("single", "tailscale"):
            with patch.dict(os.environ, {"WCDA_AUTH_MODE": mode}):
                for method, path in (
                    ("GET", "/api/account/export"),
                    ("POST", "/api/account/delete-code"),
                    ("DELETE", "/api/account"),
                ):
                    with self.subTest(mode=mode, path=path):
                        response = self.client.request(
                            method, path, headers=self.api.headers, json={}
                        )
                        self.assertEqual(response.status_code, 404)


class TestTheClaimInstructions(unittest.TestCase):
    def test_moving_rows_to_a_login_moves_every_owned_table(self) -> None:
        """A table left out of that SQL keeps its rows out of the new login's
        sight -- which is how the bag photos would have vanished."""
        root = Path(__file__).resolve().parents[1]
        text = (root / "docs" / "tailscale-setup.md").read_text(encoding="utf-8")
        moved = set(re.findall(r"^UPDATE (\w+) +SET owner = '<login>'", text, re.M))
        self.assertEqual(moved, {model.__tablename__ for model in owned_models()})


class TestHousekeeping(AccountDataTestCase):
    def test_a_deletion_is_followed_by_a_sweep_of_its_own(self) -> None:
        with patch("core.housekeeping.threading.Timer") as timer:
            sweep_soon()
        delay, action = timer.call_args.args
        # Longer than the slowest request, a scan with its 45 s budget.
        self.assertTrue(60 <= delay <= 300, delay)
        timer.return_value.start.assert_called_once_with()
        late = Seeded(owner_for(f"gone-{self.new_email()}"))
        action()
        self.assertEqual(set(self.rows(late.owner).values()), {0})

    def age_upload(self, photo: Path, days: float) -> None:
        self.sql(
            "UPDATE uploads SET created_at = now() - make_interval(secs => :s) "
            "WHERE image_name = :n",
            s=days * 86400,
            n=photo.name,
        )

    def test_a_file_that_would_not_go_goes_next_time(self) -> None:
        mine, _, photo = self.full_account()
        body = self.delete_body(mine)
        with (
            patch("core.uploads.Path.unlink", side_effect=PermissionError),
            self.assertLogs("wcda.uploads", "WARNING"),
        ):
            self.ok(self.delete(mine, body))
        self.assertTrue(photo.exists())
        run_housekeeping()
        self.assertFalse(photo.exists())
        left = self.sql("SELECT owner FROM uploads WHERE image_name = :n", n=photo.name)
        self.assertEqual(left, [])

    def test_a_photo_no_shot_uses_goes_after_a_week(self) -> None:
        browser, _, used = self.full_account()
        unused = used.with_name(self.scan(browser)["coffee_data"]["image_name"])
        self.age_upload(used, 400)
        self.age_upload(unused, 6.9)
        run_housekeeping()
        self.assertTrue(unused.is_file())
        self.age_upload(unused, 7.1)
        run_housekeeping()
        self.assertFalse(unused.exists())
        self.assertTrue(used.is_file())

    def test_a_file_with_no_row_is_never_touched(self) -> None:
        folder = uploads_dir()
        assert folder is not None
        stray = folder / f"stray-{self.new_email()}.jpg"
        stray.write_bytes(b"x")
        self.addCleanup(stray.unlink)
        os.utime(stray, (0, 0))
        run_housekeeping()
        self.assertTrue(stray.is_file())

    def test_what_another_device_saved_during_the_deletion_goes_too(self) -> None:
        late = Seeded(owner_for(f"gone-{self.new_email()}"))
        late.add_shot()
        living, living_owner, _ = self.full_account()
        before = self.rows(living_owner)
        run_housekeeping()
        self.assertEqual(set(self.rows(late.owner).values()), {0})
        self.assertEqual(self.rows(living_owner), before)
        self.ok(living.get("/api/logs"))

    def test_old_codes_and_dead_sessions_go(self) -> None:
        email = self.new_email()
        self.sign_in(email)
        sessions = (
            "SELECT s.token_hash FROM auth_sessions s "
            "JOIN accounts a ON a.id = s.account_id WHERE a.email = :e"
        )
        run_housekeeping()
        self.assertEqual(len(self.sql(sessions, e=email)), 1)
        self.assertEqual(len(self.sql("SELECT id FROM auth_challenges")), 1)

        self.age_codes(24 * 60 + 1)
        self.sql(
            "UPDATE auth_sessions SET expires_at = now() - interval '1 second' "
            "WHERE account_id = (SELECT id FROM accounts WHERE email = :e)",
            e=email,
        )
        run_housekeeping()
        self.assertEqual(self.sql(sessions, e=email), [])
        self.assertEqual(self.sql("SELECT id FROM auth_challenges"), [])

    def test_it_does_nothing_on_the_other_instances(self) -> None:
        browser, _, used = self.full_account()
        unused = used.with_name(self.scan(browser)["coffee_data"]["image_name"])
        self.age_upload(unused, 400)
        for mode in ("single", "tailscale"):
            with patch.dict(os.environ, {"WCDA_AUTH_MODE": mode}):
                self.assertIsNone(start_housekeeping())
                run_housekeeping()
                self.assertTrue(unused.is_file())


if __name__ == "__main__":
    unittest.main()
