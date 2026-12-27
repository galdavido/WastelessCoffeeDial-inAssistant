"""Accounts mode: codes, sessions, and one person never seeing another's data."""

from __future__ import annotations

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from unittest.mock import patch

from _db import AccountsTestCase
from core.accounts import normalise_email
from core.auth_codes import TooManyCodes, issue_code, redeem_code
from core.mailer import MailError, Purpose
from database.database import SessionLocal
from test_api_flows import FlowTestCase

_COFFEE = {
    "roaster": "R",
    "name": "N",
    "origin": "O",
    "process": "Washed",
    "roast_level": "Light",
}

_IP = "203.0.113.7"


class CodeTestCase(AccountsTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.email = self.new_email()

    def issue(
        self,
        email: str | None = None,
        ip: str | None = _IP,
        purpose: Purpose = "sign_in",
    ) -> tuple[str, str]:
        """A challenge and the code that was mailed for it."""
        with SessionLocal() as db:
            challenge = issue_code(db, email or self.email, ip, purpose)
        return challenge, self.mail[-1][1]

    def redeem(
        self, challenge: str, code: str, purpose: Purpose = "sign_in"
    ) -> str | None:
        with SessionLocal() as db:
            return redeem_code(db, challenge, code, purpose)

    def wrong(self, code: str) -> str:
        return f"{(int(code) + 1) % 1_000_000:06d}"


class TestCodes(CodeTestCase):
    def test_a_right_code_works_exactly_once(self) -> None:
        challenge, code = self.issue()
        self.assertRegex(code, r"^\d{6}$")
        self.assertEqual(self.redeem(challenge, code), self.email)
        self.assertIsNone(self.redeem(challenge, code))

    def test_a_code_lives_ten_minutes(self) -> None:
        challenge, code = self.issue()
        self.age_codes(9.9)
        self.assertEqual(self.redeem(challenge, code), self.email)
        challenge, code = self.issue()
        self.age_codes(10.1)
        self.assertIsNone(self.redeem(challenge, code))

    def test_a_wrong_code_does_not_spoil_the_right_one(self) -> None:
        challenge, code = self.issue()
        for _ in range(4):
            self.assertIsNone(self.redeem(challenge, self.wrong(code)))
        self.assertEqual(self.redeem(challenge, code), self.email)

    def test_five_wrong_tries_end_it(self) -> None:
        challenge, code = self.issue()
        for _ in range(5):
            self.assertIsNone(self.redeem(challenge, self.wrong(code)))
        self.assertIsNone(self.redeem(challenge, code))

    def test_a_code_only_does_what_it_was_sent_for(self) -> None:
        challenge, code = self.issue(purpose="sign_in")
        self.assertIsNone(self.redeem(challenge, code, "delete"))
        self.assertEqual(self.redeem(challenge, code), self.email)

    def test_a_code_belongs_to_its_own_challenge(self) -> None:
        """Whoever asks for codes for your address cannot use up your tries."""
        with patch("core.auth_codes.secrets.randbelow", side_effect=[1, 2]):
            mine, my_code = self.issue()
            self.age_codes(2)
            theirs, _ = self.issue()
        for _ in range(5):
            self.assertIsNone(self.redeem(theirs, my_code))
        self.assertEqual(self.redeem(mine, my_code), self.email)

    def test_guessing_in_parallel_gets_five_tries_too(self) -> None:
        challenge, code = self.issue()
        bad = self.wrong(code)
        with ThreadPoolExecutor(10) as pool:
            list(pool.map(self.redeem, [challenge] * 10, [bad] * 10))
        rows = self.sql(
            "SELECT attempts FROM auth_challenges WHERE id = :id", id=challenge
        )
        self.assertEqual(rows[0].attempts, 5)

    def test_the_right_code_twice_at_once_works_once(self) -> None:
        challenge, code = self.issue()
        with ThreadPoolExecutor(2) as pool:
            got = list(pool.map(self.redeem, [challenge] * 2, [code] * 2))
        self.assertCountEqual(got, [self.email, None])

    def test_spaces_from_pasting_do_not_matter(self) -> None:
        for shape in ("{0}{1}{2} {3}{4}{5}", " {0}{1}{2}{3}{4}{5} \n"):
            with self.subTest(shape=shape):
                self.age_codes(2)
                challenge, code = self.issue()
                pasted = shape.format(*code)
                self.assertEqual(self.redeem(challenge, pasted), self.email)

    def test_the_row_holds_neither_the_code_nor_the_ip(self) -> None:
        challenge, code = self.issue()
        row = self.sql("SELECT * FROM auth_challenges WHERE id = :id", id=challenge)[0]
        self.assertNotIn(code, [row.code_hash, row.ip_hash])
        self.assertNotIn(_IP, row.ip_hash)

    def test_addresses_are_tidied_the_same_way_every_time(self) -> None:
        self.assertEqual(normalise_email(" Anna@Example.COM "), "anna@example.com")
        for good in ("o'neil+coffee_1@mail.my-shop.co.uk", "a.b-c@x.io"):
            self.assertEqual(normalise_email(good), good)
        for bad in (
            "",
            "anna",
            "anna@",
            "@example.com",
            "anna@localhost",
            "anna@example.",
            "a b@example.com",
            "anna@example.com\nBcc: x@example.com",
            "a@b@example.com",
            # A mail header reads all of these as x@example.com: one inbox, any
            # number of "different" addresses to get around its limit.
            "a,x@example.com",
            "a<x@example.com>",
            "(a)x@example.com",
            "a;x@example.com",
            '"a"x@example.com',
            "anna\x00@example.com",
            "anna@-example.com",
            "anna@exa_mple.com",
            "ann\u00e1@example.com",
            f"{'a' * 250}@example.com",
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalise_email(bad)


class TestLimits(CodeTestCase):
    def refused(self, **kwargs: Any) -> int:
        with self.assertRaises(TooManyCodes) as ctx:
            self.issue(**kwargs)
        self.assertGreater(ctx.exception.retry_after_s, 0)
        return ctx.exception.retry_after_s

    def test_one_a_minute_and_the_first_still_works(self) -> None:
        challenge, code = self.issue()
        self.assertLessEqual(self.refused(), 60)
        self.assertEqual(len(self.mail), 1)
        self.assertEqual(self.redeem(challenge, code), self.email)

    def test_a_used_code_does_not_make_the_next_device_wait(self) -> None:
        for _ in range(5):
            self.assertEqual(self.redeem(*self.issue()), self.email)
        # But it still counts towards the hour.
        self.assertGreater(self.refused(), 60)

    def test_two_taps_at_once_send_one_mail(self) -> None:
        def tap(_: int) -> bool:
            try:
                self.issue()
            except TooManyCodes:
                return False
            return True

        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(pool.map(tap, range(4))), 1)
        self.assertEqual(len(self.mail), 1)

    def test_five_an_hour_per_address(self) -> None:
        for _ in range(5):
            self.issue()
            self.age_codes(2)
        self.assertGreater(self.refused(), 60)
        self.issue(email=self.new_email())
        self.age_codes(60)
        self.issue()

    def test_twenty_an_hour_per_ip(self) -> None:
        for _ in range(20):
            self.issue(email=self.new_email())
        self.refused(email=self.new_email())
        self.issue(email=self.new_email(), ip="203.0.113.8")

    def test_one_ipv6_home_is_one_ip(self) -> None:
        for n in range(20):
            self.issue(email=self.new_email(), ip=f"2001:db8:1:2::{n:x}")
        self.refused(email=self.new_email(), ip="2001:db8:1:2:ffff::1")
        self.issue(email=self.new_email(), ip="2001:db8:1:3::1")

    def test_a_cap_for_the_whole_server(self) -> None:
        with patch.dict(os.environ, {"WCDA_MAIL_DAILY_CAP": "2"}):
            for n in range(2):
                self.issue(email=self.new_email(), ip=f"203.0.113.{n}")
            self.refused(email=self.new_email(), ip="203.0.113.9")

    def test_a_mail_that_never_left_does_not_count(self) -> None:
        with (
            patch("core.auth_codes.send_code", side_effect=MailError),
            self.assertRaises(MailError),
        ):
            self.issue()
        self.assertEqual(self.sql("SELECT id FROM auth_challenges"), [])
        self.issue()


class TestSignIn(AccountsTestCase):
    def test_capitals_and_spaces_reach_the_same_account(self) -> None:
        email = self.new_email()
        first = self.ok(self.sign_in(email).get("/api/whoami"))
        again = self.ok(self.sign_in(f" {email.upper()} ").get("/api/whoami"))
        self.assertEqual(first, again)
        self.assertEqual(first["email"], email)
        self.assertRegex(first["owner"], r"^acct:[0-9a-f-]{36}$")
        self.assertEqual(first["auth_mode"], "accounts")

    def test_a_known_and_an_unknown_address_look_the_same(self) -> None:
        email = self.new_email()
        self.sign_in(email)
        self.age_codes(2)
        for address in (email, self.new_email()):
            body = self.ok(
                self.browser().post("/api/auth/code", json={"email": address})
            )
            self.assertEqual(list(body), ["challenge_id"])

    def test_what_goes_wrong_is_said_plainly(self) -> None:
        browser = self.browser()
        bad = browser.post("/api/auth/code", json={"email": "anna"})
        self.assertEqual(bad.status_code, 422)
        self.assertEqual(bad.json()["detail"], "Enter a valid e-mail address.")

        body = {"email": self.new_email()}
        with patch("core.auth_codes.send_code", side_effect=MailError):
            failed = browser.post("/api/auth/code", json=body)
        self.assertEqual(failed.status_code, 502)
        self.assertEqual(
            failed.json()["detail"], "Could not send the e-mail. Try again."
        )

        challenge = self.ok(browser.post("/api/auth/code", json=body))["challenge_id"]
        soon = browser.post("/api/auth/code", json=body)
        self.assertEqual(soon.status_code, 429)
        self.assertGreater(int(soon.headers["Retry-After"]), 0)
        self.assertRegex(
            soon.json()["detail"],
            r"^We have just sent a code\. You can ask for another in \d+ s\.$",
        )
        with patch("core.auth_codes.PER_EMAIL_HOUR", 1):
            later = browser.post("/api/auth/code", json=body)
        self.assertRegex(
            later.json()["detail"],
            r"^Too many codes were asked for\. Try again in \d+ minutes\.$",
        )

        for attempt in (
            {"challenge_id": challenge, "code": "nope"},
            {"challenge_id": "nope", "code": self.mail[-1][1]},
        ):
            wrong = browser.post("/api/auth/verify", json=attempt)
            self.assertEqual(wrong.status_code, 400)
            self.assertEqual(
                wrong.json()["detail"], "That code is wrong or has expired."
            )
            self.assertNotIn("set-cookie", wrong.headers)

    def test_the_other_modes_have_no_sign_in(self) -> None:
        for mode in ("single", "tailscale"):
            with patch.dict(os.environ, {"WCDA_AUTH_MODE": mode}):
                for path in ("code", "verify", "sign-out"):
                    with self.subTest(mode=mode, path=path):
                        response = self.api.post(f"/api/auth/{path}", json={})
                        self.assertEqual(response.status_code, 404)
                self.assertEqual(
                    self.ok(self.client.get("/api/version"))["auth_mode"], mode
                )
                self.assertIsNone(self.ok(self.api.get("/api/whoami"))["email"])
        version = self.ok(self.browser().get("/api/version"))
        self.assertEqual(version["auth_mode"], "accounts")


class TestInvitations(AccountsTestCase):
    def invite(self, *emails: str) -> None:
        # AccountsTestCase puts the setting back.
        os.environ["WCDA_INVITED_EMAILS"] = ",".join(emails)

    def test_an_invited_address_signs_in_however_it_is_written(self) -> None:
        email = self.new_email()
        self.invite("someone@example.com", f" {email.upper()} ")
        browser = self.sign_in(f" {email.capitalize()}")
        self.assertEqual(self.ok(browser.get("/api/whoami"))["email"], email)

    def test_anyone_else_gets_the_same_answer_but_no_mail(self) -> None:
        self.invite("someone@example.com")
        email = self.new_email()
        sent = self.ok(self.browser().post("/api/auth/code", json={"email": email}))
        self.assertEqual(list(sent), ["challenge_id"])
        self.assertEqual(self.mail, [])
        self.assertEqual(self.sql("SELECT id FROM auth_challenges"), [])
        body = {**sent, "code": "123456"}
        wrong = self.browser().post("/api/auth/verify", json=body)
        self.assertEqual(wrong.status_code, 400)

    def test_off_the_list_is_signed_out_with_the_data_kept(self) -> None:
        email = self.new_email()
        browser = self.sign_in(email)
        owner = self.ok(browser.get("/api/whoami"))["owner"]
        self.invite("someone@example.com")
        for path in ("/api/logs", "/api/whoami", "/api/account/export"):
            self.assertEqual(browser.get(path).status_code, 401, path)
        self.invite(email)
        self.assertEqual(self.ok(browser.get("/api/whoami"))["owner"], owner)

    def test_a_code_sent_before_leaving_the_list_opens_nothing(self) -> None:
        email = self.new_email()
        browser = self.browser()
        sent = self.ok(browser.post("/api/auth/code", json={"email": email}))
        self.invite("someone@example.com")
        body = {**sent, "code": self.mail[-1][1]}
        self.assertEqual(browser.post("/api/auth/verify", json=body).status_code, 400)
        self.assertEqual(
            self.sql("SELECT id FROM accounts WHERE email = :e", e=email), []
        )


class TestSessions(AccountsTestCase):
    def signed_out(self, browser: Any) -> None:
        self.assertEqual(browser.get("/api/logs").status_code, 401)

    def age_session(self, email: str, days: int) -> None:
        self.sql(
            "UPDATE auth_sessions SET "
            "last_seen_at = last_seen_at - make_interval(days => :d), "
            "expires_at = expires_at - make_interval(days => :d) "
            "WHERE account_id = (SELECT id FROM accounts WHERE email = :e)",
            d=days,
            e=email,
        )

    def test_the_cookie_is_locked_down_and_only_its_hash_is_kept(self) -> None:
        browser = self.browser()
        sent = self.ok(browser.post("/api/auth/code", json={"email": self.new_email()}))
        response = browser.post(
            "/api/auth/verify", json={**sent, "code": self.mail[-1][1]}
        )
        cookie = response.headers["set-cookie"]
        name, _, rest = cookie.partition("=")
        self.assertEqual(name, "__Host-wcda_session")
        flags = {part.strip().lower() for part in rest.split(";")[1:]}
        self.assertLessEqual({"httponly", "secure", "samesite=lax", "path=/"}, flags)
        self.assertFalse(any(flag.startswith("domain") for flag in flags))
        token = rest.split(";")[0]
        self.assertGreaterEqual(len(token), 43, "256 bits")
        hashes = [r.token_hash for r in self.sql("SELECT * FROM auth_sessions")]
        self.assertNotIn(token, hashes)

    def test_no_cookie_and_a_forged_one_are_nobody(self) -> None:
        browser = self.browser()
        self.signed_out(browser)
        browser.cookies.set("__Host-wcda_session", "forged")
        self.signed_out(browser)
        # The header another mode trusts means nothing here.
        self.assertEqual(self.api.get("/api/logs").status_code, 401)

    def test_signing_out_ends_the_session_not_just_the_cookie(self) -> None:
        browser = self.sign_in()
        token = browser.cookies["__Host-wcda_session"]
        self.ok(browser.get("/api/logs"))
        self.ok(browser.post("/api/auth/sign-out"))
        self.assertNotIn("__Host-wcda_session", browser.cookies)
        browser.cookies.set("__Host-wcda_session", token)
        self.signed_out(browser)

    def test_ninety_days_from_the_last_use(self) -> None:
        email = self.new_email()
        browser = self.sign_in(email)
        for _ in range(2):  # the second time only works if the first extended it
            self.age_session(email, 89)
            self.ok(browser.get("/api/logs"))
        self.age_session(email, 91)
        self.signed_out(browser)


class TestIsolation(FlowTestCase, AccountsTestCase):
    def test_a_page_of_another_account_cannot_save_into_this_one(self) -> None:
        """Two tabs share one cookie: signing in on one must not redirect the
        shot still open on the other."""
        old_tab = self.ok(self.sign_in().get("/api/whoami"))["owner"]
        browser = self.sign_in()
        shot = {"coffee_data": dict(_COFFEE), "actual_grind": "20"}
        refused = browser.post(
            "/api/feedback", json=shot, headers={"X-WCDA-Account": old_tab}
        )
        self.assertEqual(refused.status_code, 409)
        self.assertIn("Reload", refused.json()["detail"])
        self.assertEqual(self.ok(browser.get("/api/logs"))["entries"], [])
        mine = self.ok(browser.get("/api/whoami"))["owner"]
        self.ok(
            browser.post("/api/feedback", json=shot, headers={"X-WCDA-Account": mine})
        )

    def test_a_second_account_reaches_nothing_of_the_first(self) -> None:
        mine, theirs = self.sign_in(), self.sign_in()
        setup = self.make_setup(mine)
        scan = self.scan(mine)
        self.ok(
            mine.post(
                "/api/feedback",
                json={"coffee_data": scan["coffee_data"], "actual_grind": "20"},
            )
        )
        coffee = self.only_coffee(mine)
        photo = coffee["latest_log"]["image_url"]
        self.assertEqual(mine.get(photo).status_code, 200)

        self.assertEqual(self.ok(theirs.get("/api/logs"))["entries"], [])
        bean, grinder = coffee["bean_id"], setup["grinder"]["id"]
        gear = {"type": "grinder", "brand": "x", "model": "y"}
        for method, path, body in (
            ("GET", photo, None),
            ("GET", f"/api/beans/{bean}/shots", None),
            ("DELETE", f"/api/logs/{bean}", None),
            ("DELETE", f"/api/setups/{setup['id']}", None),
            ("PUT", "/api/setups/active", {"setup_id": setup["id"]}),
            ("PUT", f"/api/equipment/library/{grinder}", gear),
            ("DELETE", f"/api/equipment/library/{grinder}", None),
        ):
            with self.subTest(method=method, path=path):
                response = theirs.request(method, path, json=body)
                self.assertEqual(response.status_code, 404, response.text)

        self.assertIn(grinder, self.grinder_ids(mine))
        self.assertNotIn(grinder, self.grinder_ids(theirs))
        borrowed = theirs.post(
            "/api/setups",
            json={
                "name": "Borrowed",
                "grinder_id": grinder,
                "machine_id": setup["machine"]["id"],
            },
        )
        self.assertEqual(borrowed.status_code, 400)

    def grinder_ids(self, browser: Any) -> list[int]:
        library = self.ok(browser.get("/api/equipment/library"))
        return [item["id"] for item in library["grinders"]]

    def test_friends_still_share_their_equipment(self) -> None:
        with patch.dict(os.environ, {"WCDA_AUTH_MODE": "tailscale"}):
            grinder = self.make_setup()["grinder"]["id"]
            self.assertIn(grinder, self.grinder_ids(self.another_user()))


if __name__ == "__main__":
    unittest.main()
