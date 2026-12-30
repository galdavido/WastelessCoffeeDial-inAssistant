"""Bug reports: stored once, mailed once, and only where they are switched on."""

from __future__ import annotations

import io
import json
import os
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from _db import AccountsTestCase
from core.bug_reports import (
    mail_report,
    warn_if_reports_go_nowhere,
)
from core.housekeeping import run_housekeeping
from core.mailer import MailError
from core.pictures import clean_jpeg

_TO = "reports-inbox@example.com"


def picture(size: tuple[int, int] = (40, 20), kind: str = "JPEG", **save: Any) -> bytes:
    out = io.BytesIO()
    mode = "RGBA" if kind == "PNG" else "RGB"
    Image.new(mode, size).save(out, kind, **save)
    return out.getvalue()


def a_report(**changes: Any) -> dict[str, Any]:
    details = {
        "app_version": 62,
        "server_version": 62,
        "engine_version": "e1",
        "user_agent": "TestPhone",
        "screen_size": "390x844",
        "language": "hu-HU",
        "installed": True,
        "online": True,
        "screen": "tab-recipe",
        "dialog": None,
        "bean_id": 7,
        "recommendation_id": None,
        "events": [
            {
                "at": "2026-12-27T10:00:00.000Z",
                "kind": "request",
                "text": "POST /api/feedback 500 [ab12cd34]",
            }
        ],
    }
    report = {"id": str(uuid.uuid4()), "text": "It broke", "details": details}
    return {**report, **changes}


class ReportsTestCase(AccountsTestCase):
    def setUp(self) -> None:
        super().setUp()
        env = patch.dict(os.environ, {"WCDA_REPORTS_TO": _TO})
        env.start()
        self.addCleanup(env.stop)
        self.sent: list[dict[str, Any]] = []
        self.mail_fails = False

        def catch(**mail: Any) -> None:
            if self.mail_fails:
                raise MailError("down")
            self.sent.append(mail)

        sender = patch("core.bug_reports.send_report", catch)
        sender.start()
        self.addCleanup(sender.stop)
        # The limits count what earlier tests sent, too.
        self.sql("DELETE FROM bug_reports")

    def send(
        self, browser: Any, report: dict[str, Any] | None = None, *images: bytes
    ) -> Any:
        files = [("screenshots", ("s.jpg", image, "image/jpeg")) for image in images]
        return browser.post(
            "/api/reports",
            data={"report": json.dumps(report or a_report())},
            files=files or None,
        )

    def stored(self) -> Any:
        return self.sql(
            "SELECT id, owner, text, details_json, mailed_at FROM bug_reports"
        )

    def add_stored(self, owner: str, count: int, days: float = 0) -> None:
        for _ in range(count):
            self.sql(
                "INSERT INTO bug_reports (id, owner, created_at, text, details_json, "
                "mailed_at) VALUES (:id, :o, now() - make_interval(secs => :s), 't', "
                "'{}', now())",
                id=str(uuid.uuid4()),
                o=owner,
                s=days * 86400,
            )

    def owner(self, browser: Any) -> str:
        return str(self.ok(browser.get("/api/whoami"))["owner"])


class TestSending(ReportsTestCase):
    def test_it_is_stored_and_mailed_with_the_testers_address(self) -> None:
        email = self.new_email()
        browser = self.sign_in(email)
        report = a_report()
        answer = self.ok(self.send(browser, report, picture()))
        self.assertEqual(answer, {"status": "received"})

        (row,) = self.stored()
        self.assertEqual((row.id, row.owner), (report["id"], self.owner(browser)))
        self.assertIsNotNone(row.mailed_at)
        self.assertEqual(json.loads(row.details_json)["user_agent"], "TestPhone")

        (mail,) = self.sent
        self.assertEqual((mail["to"], mail["reply_to"]), (_TO, email))
        self.assertEqual((mail["text"], mail["report_id"]), ("It broke", report["id"]))
        self.assertEqual(len(mail["images"]), 1)
        self.assertRegex(mail["details"], r"Received: \d{4}-\d\d-\d\d \d\d:\d\d UTC")
        for expected in (
            "2026-12-27 10:00:00",
            "TestPhone",
            "tab-recipe",
            "POST /api/feedback 500 [ab12cd34]",
        ):
            self.assertIn(expected, mail["details"])

    def test_the_same_report_twice_is_one(self) -> None:
        browser, report = self.sign_in(), a_report()
        for _ in range(2):
            self.ok(self.send(browser, report, picture()))
        self.assertEqual((len(self.stored()), len(self.sent)), (1, 1))

    def test_someone_elses_id_is_refused(self) -> None:
        report = a_report()
        self.ok(self.send(self.sign_in(), report))
        before = self.stored()
        response = self.send(self.sign_in(), {**report, "text": "mine"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.stored(), before)

    def test_it_needs_a_sign_in(self) -> None:
        self.assertEqual(self.send(self.browser()).status_code, 401)

    def test_it_does_not_exist_elsewhere(self) -> None:
        browser = self.sign_in()
        for change in (
            {"WCDA_AUTH_MODE": "single"},
            {"WCDA_AUTH_MODE": "tailscale"},
            {"WCDA_REPORTS_TO": ""},
        ):
            with self.subTest(change=change), patch.dict(os.environ, change):
                self.assertEqual(self.send(browser).status_code, 404)
        self.assertEqual(self.stored(), [])

    def test_the_version_says_whether_there_is_a_form(self) -> None:
        with patch.dict(os.environ, {"WCDA_CONTACT_EMAIL": "help@example.com"}):
            response = self.client.get("/api/version")
            body = self.ok(response)
            self.assertIs(body["bug_reports"], True)
            self.assertEqual(body["contact_email"], "help@example.com")
            self.assertNotIn(_TO, response.text)
            with patch.dict(os.environ, {"WCDA_AUTH_MODE": "single"}):
                body = self.ok(self.client.get("/api/version"))
                self.assertIs(body["bug_reports"], False)
                self.assertIsNone(body["contact_email"])
        with patch.dict(os.environ, {"WCDA_REPORTS_TO": " "}):
            body = self.ok(self.client.get("/api/version"))
            self.assertIs(body["bug_reports"], False)

    def test_startup_warns_when_reports_go_nowhere(self) -> None:
        with self.assertNoLogs("wcda.reports"):
            warn_if_reports_go_nowhere()
        with (
            patch.dict(os.environ, {"WCDA_REPORTS_TO": ""}),
            self.assertLogs("wcda.reports", "WARNING"),
        ):
            warn_if_reports_go_nowhere()


class TestMailing(ReportsTestCase):
    def test_a_mail_that_fails_goes_out_with_the_daily_run(self) -> None:
        browser = self.sign_in()
        self.mail_fails = True
        self.ok(self.send(browser))
        run_housekeeping()  # still down, and that does not stop it
        self.assertIsNone(self.stored()[0].mailed_at)
        self.mail_fails = False
        run_housekeeping()
        run_housekeeping()
        self.assertEqual(len(self.sent), 1)
        self.assertIsNotNone(self.stored()[0].mailed_at)

    def test_an_account_deleted_before_the_mail_sends_nothing(self) -> None:
        mail_report(str(uuid.uuid4()))
        self.sql(
            "INSERT INTO bug_reports (id, owner, created_at, text, details_json) "
            "VALUES ('gone', 'acct:gone', now(), 't', '{}')"
        )
        mail_report("gone")
        self.assertEqual(self.sent, [])

    def test_one_that_cannot_be_mailed_does_not_hold_up_the_rest(self) -> None:
        browser = self.sign_in()
        self.mail_fails = True
        for _ in range(2):
            self.ok(self.send(browser))
        self.mail_fails = False
        first = self.stored()[0].id
        self.sql("UPDATE bug_reports SET details_json = 'x' WHERE id = :i", i=first)
        with self.assertLogs("wcda.reports", "WARNING"):
            run_housekeeping()
        self.assertEqual(len(self.sent), 1)

    def test_old_ones_that_are_always_refused_do_not_block_new_ones(self) -> None:
        browser = self.sign_in()
        self.mail_fails = True
        for text in ("bad", "bad", "bad", "good"):
            self.ok(self.send(browser, a_report(text=text)))

        def refuse(**mail: Any) -> None:
            if mail["text"] == "bad":
                raise MailError("refused")
            self.sent.append(mail)

        with patch("core.bug_reports.send_report", refuse):
            run_housekeeping()
        self.assertEqual([mail["text"] for mail in self.sent], ["good"])

    def test_a_mail_server_that_is_down_is_not_asked_for_every_report(self) -> None:
        browser = self.sign_in()
        self.mail_fails = True
        for _ in range(5):
            self.ok(self.send(browser))
        with patch("core.bug_reports.send_report", side_effect=MailError("down")) as m:
            run_housekeeping()
        self.assertEqual(m.call_count, 3)

    def test_what_a_report_says_never_reaches_the_log(self) -> None:
        browser = self.sign_in()
        self.sql(
            "ALTER TABLE bug_reports ADD CONSTRAINT no_go CHECK (text <> 'private')"
        )
        self.addCleanup(self.sql, "ALTER TABLE bug_reports DROP CONSTRAINT no_go")
        client = TestClient(
            browser.app,
            base_url="https://testserver",
            cookies=browser.cookies,
            raise_server_exceptions=False,
        )
        with self.assertLogs("wcda", "ERROR") as logs:
            response = self.send(client, a_report(text="private"))
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("private", "\n".join(logs.output))

    def test_reports_go_after_ninety_days(self) -> None:
        self.ok(self.send(self.sign_in(), None, picture()))
        old = self.stored()[0]
        self.sql(
            "UPDATE bug_reports SET created_at = now() - interval '91 days' "
            "WHERE id = :i",
            i=old.id,
        )
        self.add_stored(old.owner, 1, days=89)
        run_housekeeping()
        self.assertEqual([row.text for row in self.stored()], ["t"])
        left = self.sql(
            "SELECT position FROM bug_report_images WHERE report_id = :i", i=old.id
        )
        self.assertEqual(left, [])


class TestLimits(ReportsTestCase):
    def test_ten_a_day_per_account(self) -> None:
        browser = self.sign_in()
        owner = self.owner(browser)
        self.add_stored(owner, 10, days=1.01)
        self.add_stored(owner, 9)
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(self.send, [browser] * 2))
        self.assertCountEqual([a.status_code for a in answers], [200, 429])
        refused = next(a for a in answers if a.status_code == 429)
        self.assertGreater(int(refused.headers["Retry-After"]), 23 * 3600)
        # Someone else still can.
        self.ok(self.send(self.sign_in()))

    def test_over_the_limit_no_picture_is_unpacked(self) -> None:
        browser = self.sign_in()
        self.add_stored(self.owner(browser), 10)
        self.assertEqual(self.send(browser, None, b"no picture").status_code, 429)

    def test_a_repeat_at_the_limit_is_still_a_repeat(self) -> None:
        browser, report = self.sign_in(), a_report()
        self.ok(self.send(browser, report))
        self.add_stored(self.owner(browser), 9)
        self.ok(self.send(browser, report))

    def test_a_hundred_a_day_for_the_server(self) -> None:
        self.add_stored("acct:others", 99)
        self.ok(self.send(self.sign_in()))
        self.assertEqual(self.send(self.sign_in()).status_code, 429)


class TestWhatIsAccepted(ReportsTestCase):
    def image(self) -> Any:
        (row,) = self.sql("SELECT image FROM bug_report_images")
        return Image.open(io.BytesIO(row.image))

    def test_screenshots_are_made_again(self) -> None:
        exif = Image.Exif()
        exif.get_ifd(0x8825)[1] = "N"  # GPS
        exif[0x010F] = "SecretPhone"
        content = picture((3000, 1500), exif=exif)
        self.assertIn(b"SecretPhone", content)
        self.ok(self.send(self.sign_in(), None, content))
        made = self.image()
        self.assertEqual((made.format, made.size), ("JPEG", (2000, 1000)))
        self.assertEqual(dict(made.getexif()), {})

    def test_a_transparent_png_is_fine(self) -> None:
        self.ok(self.send(self.sign_in(), None, picture(kind="PNG")))
        # On white: a page is, and black would swallow its text.
        self.assertGreater(self.image().getpixel((5, 5))[0], 250)

    def test_bad_screenshots_are_refused_and_nothing_is_stored(self) -> None:
        browser = self.sign_in()
        whole = picture()
        cases: tuple[tuple[int, tuple[bytes, ...]], ...] = (
            (400, (b"not a picture",)),
            (400, (b"",)),
            (400, (whole[: len(whole) // 2],)),
            (400, (picture((5_001, 5_000), "PNG"),)),
            (400, (picture((10_201, 5_000)),)),
            (400, (picture(kind="GIF"),)),
            (413, (whole + b"\0" * (8 * 1024 * 1024),)),
            (400, (whole,) * 4),
        )
        for status, images in cases:
            with self.subTest(status=status, first=images[0][:12]):
                response = self.send(browser, None, *images)
                self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(self.stored(), [])

    def test_a_big_photo_is_fine(self) -> None:
        self.ok(self.send(self.sign_in(), None, picture((8000, 6000))))
        self.assertEqual(self.image().size, (2000, 1500))

    def test_pictures_are_unpacked_one_at_a_time(self) -> None:
        """A small file can unpack to a hundred megabytes, and the container
        has room for one of those."""
        busy, most = 0, 0
        original = Image.open

        def slow(*args: Any, **kwargs: Any) -> Any:
            nonlocal busy, most
            busy += 1
            most = max(most, busy)
            time.sleep(0.05)
            busy -= 1
            return original(*args, **kwargs)

        with patch("core.pictures.Image.open", slow), ThreadPoolExecutor(4) as pool:
            list(pool.map(clean_jpeg, [picture()] * 4, [100] * 4))
        self.assertEqual(most, 1)

    def test_bad_text_and_details_are_refused(self) -> None:
        browser = self.sign_in()
        details = a_report()["details"]
        event = details["events"][0]
        for bad in (
            {"text": " \n "},
            {"text": "x" * 4001},
            {"text": "a\0b"},
            {"id": "no"},
            {"more": 1},
            {"details": {**details, "events": [event] * 21}},
            {"details": {**details, "events": [{**event, "text": "x" * 301}]}},
            {"details": {**details, "screen": "a\0b"}},
            {"details": {**details, "extra": 1}},
        ):
            with self.subTest(bad=str(bad)[:60]):
                response = self.send(browser, a_report(**bad))
                self.assertEqual(response.status_code, 422, response.text)
        response = browser.post("/api/reports", data={"report": "{"})
        self.assertEqual(response.status_code, 422)
        self.ok(self.send(browser, a_report(text="x" * 4000)))
        self.assertEqual(len(self.stored()), 1)


if __name__ == "__main__":
    unittest.main()
