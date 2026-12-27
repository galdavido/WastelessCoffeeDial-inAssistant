"""Accounts mode is reachable from the internet, so request bodies are bounded."""

from __future__ import annotations

import os
import unittest
from collections.abc import Iterator
from itertools import chain
from unittest.mock import patch

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from core.body_limit import MAX_BODY_BYTES, BodyLimit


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
        yield b"x" * min(total, 1024 * 1024)
        total -= 1024 * 1024


class TestBodyLimit(unittest.TestCase):
    def test_a_body_over_the_limit_is_refused(self) -> None:
        with patch.dict(os.environ, {"WCDA_AUTH_MODE": "accounts"}):
            for body in (b"x" * (MAX_BODY_BYTES + 1), _chunks(MAX_BODY_BYTES + 1)):
                response = _client().post("/size", content=body)
                self.assertEqual(response.status_code, 413)
                self.assertEqual(
                    response.json(), {"detail": "That is too much to upload at once."}
                )

    def test_one_at_the_limit_is_not(self) -> None:
        with patch.dict(os.environ, {"WCDA_AUTH_MODE": "accounts"}):
            for body in (b"x" * MAX_BODY_BYTES, _chunks(MAX_BODY_BYTES), b""):
                self.assertEqual(_client().post("/size", content=body).status_code, 200)

    def test_the_other_modes_are_as_they_were(self) -> None:
        with patch.dict(os.environ, {"WCDA_AUTH_MODE": "single"}):
            response = _client().post("/size", content=b"x" * (MAX_BODY_BYTES + 1))
        self.assertEqual(response.json(), MAX_BODY_BYTES + 1)

    def test_the_real_app_has_it(self) -> None:
        from core.web_server import app

        start = (
            b'--x\r\nContent-Disposition: form-data; name="file"; '
            b'filename="a.png"\r\n\r\n'
        )
        with patch.dict(os.environ, {"WCDA_AUTH_MODE": "accounts"}):
            for body in (
                start + b"x" * MAX_BODY_BYTES,
                chain([start], _chunks(MAX_BODY_BYTES)),
            ):
                response = TestClient(app).post(
                    "/api/analyze",
                    content=body,
                    headers={"Content-Type": "multipart/form-data; boundary=x"},
                )
                self.assertEqual(response.status_code, 413)


if __name__ == "__main__":
    unittest.main()
