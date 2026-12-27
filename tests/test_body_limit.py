"""Accounts mode is reachable from the internet, so request bodies are bounded."""

from __future__ import annotations

import os
import unittest
from collections.abc import Iterator
from itertools import chain
from typing import Any
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from _db import AccountsTestCase
from core.body_limit import MAX_BODY_BYTES, MAX_UPLOAD_BODY_BYTES, BodyLimit
from test_api_flows import FlowTestCase

_TOO_MUCH = {"detail": "That is too much to upload at once."}
_FORM = {"Content-Type": "multipart/form-data; boundary=x"}
_FORM_START = (
    b'--x\r\nContent-Disposition: form-data; name="file"; filename="a.png"\r\n'
    b"Content-Type: image/png\r\n\r\n"
)


def _client() -> TestClient:
    app = FastAPI()
    app.add_middleware(BodyLimit)

    @app.post("/size")
    async def size(request: Request) -> int:  # pyright: ignore[reportUnusedFunction]
        return len(await request.body())

    return TestClient(app)


def _chunks(total: int) -> Iterator[bytes]:
    """Sent without a Content-Length."""
    while total > 0:
        yield b"x" * min(total, 64 * 1024)
        total -= 64 * 1024


class TestBodyLimit(unittest.TestCase):
    def test_a_body_over_the_limit_is_refused(self) -> None:
        with patch.dict(os.environ, {"WCDA_AUTH_MODE": "accounts"}):
            for body in (b"x" * (MAX_BODY_BYTES + 1), _chunks(MAX_BODY_BYTES + 1)):
                response = _client().post("/size", content=body)
                self.assertEqual(response.status_code, 413)
                self.assertEqual(response.json(), _TOO_MUCH)

    def test_one_at_the_limit_is_not(self) -> None:
        with patch.dict(os.environ, {"WCDA_AUTH_MODE": "accounts"}):
            for body in (b"x" * MAX_BODY_BYTES, _chunks(MAX_BODY_BYTES), b""):
                self.assertEqual(_client().post("/size", content=body).status_code, 200)

    def test_the_other_modes_are_as_they_were(self) -> None:
        with patch.dict(os.environ, {"WCDA_AUTH_MODE": "single"}):
            response = _client().post("/size", content=b"x" * (MAX_BODY_BYTES + 1))
        self.assertEqual(response.json(), MAX_BODY_BYTES + 1)


class TestInTheApp(FlowTestCase, AccountsTestCase):
    def upload(self, browser: Any, body: Any, path: str = "/api/analyze") -> Any:
        return browser.post(path, content=body, headers=_FORM)

    def test_a_stranger_cannot_send_json_that_fills_the_memory(self) -> None:
        # Megabytes of [[],[],...] take fifty times their size once parsed.
        body = b"[" + b"[]," * 350_000 + b"[]]"
        response = self.browser().post(
            "/api/auth/code",
            content=body,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(response.status_code, 413)

    def test_an_upload_from_a_stranger_is_never_stored(self) -> None:
        forged = self.browser()
        forged.cookies.set("__Host-wcda_session", "forged")
        removed = self.sign_in()
        os.environ["WCDA_INVITED_EMAILS"] = "someone@example.com"
        for name, browser in {
            "nobody": self.browser(),
            "forged": forged,
            "removed": removed,
        }.items():
            for path in ("/api/analyze", "/api/reports"):
                with (
                    self.subTest(name, path=path),
                    patch("starlette.requests.MultiPartParser") as parser,
                ):
                    body = chain([_FORM_START], _chunks(1024 * 1024))
                    # 401, on which the app asks to sign in and sends it again.
                    self.assertEqual(self.upload(browser, body, path).status_code, 401)
                    parser.assert_not_called()

    def test_an_invited_person_may_upload_up_to_the_larger_limit(self) -> None:
        browser = self.sign_in()
        self.make_setup(browser)
        big = self.upload(
            browser, _FORM_START + b"x" * (9 * 1024 * 1024) + b"\r\n--x--"
        )
        self.assertIn("8 MB", big.json()["detail"], "the route's own answer")
        for body in (
            _FORM_START + b"x" * MAX_UPLOAD_BODY_BYTES,
            chain([_FORM_START], _chunks(MAX_UPLOAD_BODY_BYTES)),
        ):
            over = self.upload(browser, body)
            self.assertEqual((over.status_code, over.json()), (413, _TOO_MUCH))


if __name__ == "__main__":
    unittest.main()
