"""Smoke tests for app wiring that do not need a database.

The TestClient is used without its context manager so the startup lifespan
(which runs migrations against a real database) does not execute.
"""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient

from core.routes.common import STATIC_DIR, active_setup
from core.web_server import app
from database.models import BrewSetup

client = TestClient(app)


class TestWebAppWiring(unittest.TestCase):
    def setUp(self) -> None:
        # Someone who has chosen their gear: without it a recipe route answers
        # 409 before it looks at anything else.
        app.dependency_overrides[active_setup] = lambda: BrewSetup()
        self.addCleanup(app.dependency_overrides.pop, active_setup)

    def test_healthz(self) -> None:
        response = client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_index_is_served(self) -> None:
        response = client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response.headers["content-type"])

    def test_security_headers_present(self) -> None:
        response = client.get("/healthz")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])

    def test_service_worker_headers(self) -> None:
        response = client.get("/sw.js")
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers["content-type"])
        self.assertEqual(response.headers["Service-Worker-Allowed"], "/")

    def test_analyze_rejects_non_image(self) -> None:
        response = client.post(
            "/api/analyze",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        self.assertEqual(response.status_code, 400)

    def test_recommendation_requires_coffee_data(self) -> None:
        response = client.post("/api/recommendation", json={})
        self.assertEqual(response.status_code, 422)

    def test_recommendation_rejects_non_positive_dose(self) -> None:
        response = client.post(
            "/api/recommendation",
            json={"coffee_data": {"name": "Test"}, "dose_g": 0},
        )
        # Rejected by the schema, before any database work.
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"][0]["loc"], ["body", "dose_g"])

    def test_app_shell_is_revalidated(self) -> None:
        # Without no-cache the browser may serve a stale app.js alongside a
        # fresh style.css, which renders the log cards incorrectly.
        for path in ("/", "/static/app.js", "/static/style.css"):
            response = client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertEqual(response.headers.get("Cache-Control"), "no-cache", path)

    def test_api_calls_go_through_one_helper(self) -> None:
        """apiFetch is what offers to sign in again when a session has ended.

        Only what works signed out may call fetch itself.
        """
        script = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        bare = re.findall(r"(?<![\w.])fetch\(([^,)]*)", script)
        allowed = {"'/api/version'", "'/api/auth/' + name", "path"}
        self.assertEqual(set(bare), allowed)
        self.assertEqual(bare.count("path"), 1, "only apiFetch passes a path on")

    def test_the_page_knows_gear_not_setups(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        script = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        for name, text in (("index.html", html), ("app.js", script)):
            self.assertIsNone(re.search("setup", text, re.IGNORECASE), name)
        self.assertIn("/api/gear", script)
        for element in (
            "gear-dialog",
            "gear-grinder",
            "gear-machine",
            "settings-grinder",
            "settings-machine",
            "btn-add-grinder",
            "btn-add-machine",
        ):
            self.assertEqual(html.count(f'id="{element}"'), 1, element)

    def test_the_search_reports_to_a_screen_reader(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('id="btn-look-up"'), 1)
        status = re.search(r'<[^>]*id="look-up-status"[^>]*>', html)
        assert status is not None
        self.assertIn('aria-live="polite"', status.group())

    def test_every_element_the_script_asks_for_exists(self) -> None:
        """on() and $() pass over a missing id in silence."""
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        script = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        wanted = set(re.findall(r"(?:\bon|\$)\('([\w-]+)'", script))
        self.assertEqual({i for i in wanted if f'id="{i}"' not in html}, set())

    def test_every_failure_can_be_reported(self) -> None:
        """showError notes what went wrong and offers the report form."""
        script = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
        self.assertGreater(script.count("showError('"), 10)
        for mark in ("❌", "⚠️"):
            self.assertNotIn(f"showToast('{mark}", script)

    def test_the_report_form_is_in_the_page(self) -> None:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        for name in (
            "report-dialog",
            "report-text",
            "report-files",
            "report-details",
            "btn-report",
            "signin-contact",
        ):
            self.assertIn(f'id="{name}"', html)

    def test_pages_carry_no_inline_styles(self) -> None:
        """The CSP is default-src 'self', so inline styles are silently dropped.

        One did exist -- style="margin-top:16px" in the equipment form -- and
        the browser has been refusing it, and logging a CSP error, all along.
        """
        static = Path(__file__).resolve().parents[1] / "src" / "web" / "static"
        for name in ("index.html", "admin.html"):
            html = (static / name).read_text(encoding="utf-8")
            self.assertNotIn(" style=", html, name)
            self.assertNotIn("<style", html, name)

    def test_every_origin_flag_has_landscape_colours(self) -> None:
        """A country added to ORIGIN_FLAGS alone would silently draw the
        neutral dusk scene instead of its own colours."""
        static = Path(__file__).resolve().parents[1] / "src" / "web" / "static"
        script = (static / "app.js").read_text(encoding="utf-8")
        flags = script.split("const ORIGIN_FLAGS = [")[1].split("];")[0]
        scenes = script.split("const FLAG_SCENES = {")[1].split("};")[0]
        tones = script.split("const TONES = {")[1].split("};")[0]

        used = set(re.findall(r"\['[^']+', '([^']+)'\]", flags))
        drawn = dict(re.findall(r"'([^']+)': '([^']+)'", scenes))
        self.assertEqual(used, set(drawn))

        known = set(re.findall(r"(\w+): \[", tones))
        for flag, scene in drawn.items():
            self.assertEqual(len(scene.split()), 5, flag)
            self.assertLessEqual(set(scene.split()), known, flag)

    def test_static_assets_are_version_pinned(self) -> None:
        # The ?v= query must be present so a redeploy cannot reuse a cached URL.
        body = client.get("/").text
        self.assertRegex(body, r'href="/static/style\.css\?v=\d+"')
        self.assertRegex(body, r'src="/static/app\.js\?v=\d+"')

    def test_version_references_do_not_drift(self) -> None:
        """sw.js, index.html and /api/version must all agree.

        The app shows a version chip so the user can tell whether a deploy
        reached their phone. That is only trustworthy if the number cannot
        disagree with itself, and it lives in several hand-edited places.
        """
        static = Path(__file__).resolve().parents[1] / "src" / "web" / "static"

        match = re.search(
            r"const CACHE\s*=\s*'wcda-v(\d+)'",
            (static / "sw.js").read_text(encoding="utf-8"),
        )
        self.assertIsNotNone(match, "sw.js CACHE version not found")
        assert match is not None
        cache_version = int(match.group(1))

        # Every page, not just index.html: admin.html pins the same way, and a
        # page left behind at an older ?v= is exactly the torn-cache bug this
        # whole scheme exists to prevent.
        for page in sorted(static.glob("*.html")):
            html = page.read_text(encoding="utf-8")
            pinned = re.findall(r"/static/[\w./-]+\.(?:css|js)\?v=(\d+)", html)
            self.assertTrue(pinned, f"no version-pinned assets in {page.name}")
            self.assertEqual(
                {int(v) for v in pinned},
                {cache_version},
                f"{page.name} ?v= does not match sw.js CACHE",
            )

            # A newly added tag without ?v= would silently escape the pinning.
            unpinned = re.findall(
                r'(?:href|src)="(/static/[\w./-]+\.(?:css|js))"', html
            )
            self.assertEqual(
                unpinned, [], f"unversioned static assets in {page.name}: {unpinned}"
            )

        served = client.get("/api/version").json()
        self.assertEqual(served["asset_version"], cache_version)

    def test_version_endpoint_shape(self) -> None:
        response = client.get("/api/version")
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("asset_version", body)
        self.assertIn("engine_version", body)

    def test_recommendation_accepts_a_bean_id_instead_of_coffee_data(self) -> None:
        """A saved coffee is identified by id, not by resending its fields.

        Asserted against the schema rather than the route: reaching the route
        needs a database, and these tests run without one.
        """
        from pydantic import ValidationError

        from core.web_schemas import RecommendationRequest

        self.assertEqual(RecommendationRequest(bean_id=7).bean_id, 7)
        self.assertIsNone(RecommendationRequest(bean_id=7).coffee_data)
        self.assertEqual(
            RecommendationRequest(coffee_data={"name": "Test"}).coffee_data,
            {"name": "Test"},
        )
        with self.assertRaises(ValidationError):
            RecommendationRequest()

    def test_feedback_accepts_a_fractional_shot_time(self) -> None:
        """The wizard's timer reports tenths of a second.

        `time_s: int` rejected every timed shot with a 422, so pressing "Log
        this shot" after using the timer could never save. Asserted at the
        schema, since reaching the route needs a database.
        """
        from core.web_schemas import FeedbackRequest, LogDetailsInput

        body = FeedbackRequest(coffee_data={}, time_s=27.3)
        self.assertEqual(body.time_s, 27.3)
        self.assertEqual(LogDetailsInput(time_s=27.5).time_s, 27.5)

    def test_fractional_shot_time_is_rounded_to_whole_seconds(self) -> None:
        # dial_in_logs.time_s is an Integer column, so the tenths are rounded
        # off at the boundary rather than reaching the database.
        from core.shots import resolve_log_values
        from core.web_schemas import LogDetailsInput

        class _Db:
            """Stands in for the session; the only read is the dose default,
            and returning nothing leaves it on its built-in fallback."""

            def query(self, *_: object) -> _Db:
                return self

            def filter(self, *_: object) -> _Db:
                return self

            def first(self) -> None:
                return None

        values = resolve_log_values(LogDetailsInput(time_s=27.6), _Db(), "owner")
        self.assertEqual(values["time_s"], 28)


class TestRequestIdentity(unittest.TestCase):
    """core.auth: which owner a request's data is scoped to.

    The friends instance is multi-user; every user-scoped route now depends on
    `get_owner`. These assert the two modes without a database.
    """

    def setUp(self) -> None:
        self._saved = {
            k: os.environ.get(k) for k in ("WCDA_AUTH_MODE", "WCDA_SINGLE_USER")
        }

    def tearDown(self) -> None:
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _request(self, headers: dict[str, str] | None = None) -> Any:
        from starlette.datastructures import Headers
        from starlette.requests import Request

        raw = Headers(headers or {}).raw
        return Request({"type": "http", "headers": raw})

    def test_single_mode_maps_every_request_to_one_owner(self) -> None:
        from core.auth import get_owner

        os.environ["WCDA_AUTH_MODE"] = "single"
        os.environ["WCDA_SINGLE_USER"] = "barista"
        # The header a tailscale deployment would trust is ignored here.
        owner = get_owner(self._request({"Tailscale-User-Login": "someone@else"}))
        self.assertEqual(owner, "barista")

    def test_tailscale_mode_takes_the_identity_from_the_header(self) -> None:
        from core.auth import get_owner

        os.environ["WCDA_AUTH_MODE"] = "tailscale"
        owner = get_owner(self._request({"Tailscale-User-Login": "Alice@example.com"}))
        self.assertEqual(owner, "alice@example.com")

    def test_tailscale_mode_rejects_a_request_without_the_header(self) -> None:
        from fastapi import HTTPException

        from core.auth import get_owner

        os.environ["WCDA_AUTH_MODE"] = "tailscale"
        with self.assertRaises(HTTPException) as ctx:
            get_owner(self._request())
        self.assertEqual(ctx.exception.status_code, 401)

    def test_an_unknown_mode_refuses_to_start(self) -> None:
        """A typo used to mean `single`: one account shared by every visitor."""
        from core.auth import check_auth_config

        os.environ["WCDA_AUTH_MODE"] = "acounts"
        with self.assertRaises(RuntimeError) as ctx:
            check_auth_config()
        for word in ("acounts", "single", "tailscale", "accounts"):
            self.assertIn(word, str(ctx.exception))

    def test_an_unknown_mode_is_nobody(self) -> None:
        from fastapi import HTTPException

        from core.auth import get_owner

        os.environ["WCDA_AUTH_MODE"] = "acounts"
        with self.assertRaises(HTTPException) as ctx:
            get_owner(self._request())
        self.assertEqual(ctx.exception.status_code, 500)

    def test_unset_is_still_single(self) -> None:
        from core.auth import check_auth_config, get_owner

        os.environ.pop("WCDA_SINGLE_USER", None)
        for value in (None, ""):
            with self.subTest(value=value):
                os.environ.pop("WCDA_AUTH_MODE", None)
                if value is not None:
                    os.environ["WCDA_AUTH_MODE"] = value
                check_auth_config()
                self.assertEqual(get_owner(self._request()), "owner")

    def test_accounts_mode_needs_a_secret_and_mail(self) -> None:
        from core.auth import check_auth_config

        secret = {"WCDA_AUTH_SECRET": "s" * 32}
        smtp = {
            "WCDA_SMTP_HOST": "mail.test",
            "WCDA_MAIL_FROM": "a@mail.test",
            "WCDA_INVITED_EMAILS": "*",
        }
        alone = {k: v for k, v in smtp.items() if k != "WCDA_INVITED_EMAILS"}
        good: tuple[dict[str, str], ...] = (
            {**secret, "WCDA_MAIL": "log", "WCDA_INVITED_EMAILS": "*"},
            {**secret, **smtp},
            {**secret, **smtp, "WCDA_MAIL_DAILY_CAP": "50"},
            {**secret, **smtp, "WCDA_INVITED_EMAILS": " Anna@Example.com, b@x.hu ,"},
        )
        bad: tuple[dict[str, str], ...] = (
            {**smtp},
            {"WCDA_AUTH_SECRET": "s" * 31, **smtp},
            {**secret, "WCDA_INVITED_EMAILS": "*"},
            {**secret, **smtp, "WCDA_SMTP_HOST": ""},
            {**secret, **smtp, "WCDA_MAIL_FROM": ""},
            {**secret, **alone},
            {**secret, **alone, "WCDA_INVITED_EMAILS": " , "},
            {**secret, **alone, "WCDA_INVITED_EMAILS": "anna@example.com;b@x.hu"},
            {**secret, **alone, "WCDA_INVITED_EMAILS": "anna@example.com,*"},
            {**secret, **smtp, "WCDA_MAIL": "logg"},
            {**secret, **smtp, "WCDA_MAIL_DAILY_CAP": "0"},
            {**secret, **smtp, "WCDA_MAIL_DAILY_CAP": "many"},
            {**secret, **smtp, "WCDA_AI_DAILY_CAP": "0"},
        )
        for env in good:
            with self.subTest(good=env), patch.dict(os.environ, env):
                os.environ["WCDA_AUTH_MODE"] = "accounts"
                check_auth_config()
        for env in bad:
            with self.subTest(bad=env), patch.dict(os.environ, env):
                os.environ["WCDA_AUTH_MODE"] = "accounts"
                with self.assertRaises(RuntimeError):
                    check_auth_config()

    def test_startup_checks_the_mode_before_touching_the_database(self) -> None:
        from core.web_server import app

        os.environ["WCDA_AUTH_MODE"] = "acounts"
        with (
            patch("core.web_server.run_migrations") as migrate,
            self.assertRaises(RuntimeError),
            TestClient(app),
        ):
            pass
        migrate.assert_not_called()

    def test_user_scoped_route_is_401_without_an_identity_in_tailscale_mode(
        self,
    ) -> None:
        os.environ["WCDA_AUTH_MODE"] = "tailscale"
        # A well-formed body: the only thing left that can fail is the identity.
        response = client.post(
            "/api/recommendation", json={"coffee_data": {"name": "Test"}}
        )
        self.assertEqual(response.status_code, 401)

    def test_whoami_reports_the_single_user_owner(self) -> None:
        os.environ["WCDA_AUTH_MODE"] = "single"
        os.environ["WCDA_SINGLE_USER"] = "owner"
        response = client.get("/api/whoami")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"owner": "owner", "auth_mode": "single", "email": None}
        )

    def test_whoami_reports_the_tailscale_identity(self) -> None:
        os.environ["WCDA_AUTH_MODE"] = "tailscale"
        response = client.get(
            "/api/whoami", headers={"Tailscale-User-Login": "Friend@example.com"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"owner": "friend@example.com", "auth_mode": "tailscale", "email": None},
        )

    def test_whoami_is_401_without_an_identity(self) -> None:
        """The one route a confused friend can be asked to open.

        It touches no database, so a 401 here isolates the problem to Tailscale
        identity rather than anything in the app.
        """
        os.environ["WCDA_AUTH_MODE"] = "tailscale"
        response = client.get("/api/whoami")
        self.assertEqual(response.status_code, 401)
        self.assertIn("ts.net", response.json()["detail"])


if __name__ == "__main__":
    unittest.main()
