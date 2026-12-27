"""Every request has an id, and the log repeats it when the server failed."""

from __future__ import annotations

import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.request_id import install_request_ids, request_id
from core.routes.common import server_error
from core.web_server import app as real_app


def _app() -> FastAPI:
    app = FastAPI()
    install_request_ids(app)

    @app.get("/ok")
    def ok() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"id": request_id()}

    @app.get("/boom")
    def boom() -> None:  # pyright: ignore[reportUnusedFunction]
        raise ValueError("secret")

    @app.get("/handled")
    def handled() -> None:  # pyright: ignore[reportUnusedFunction]
        try:
            raise ValueError("inner")
        except ValueError as exc:
            raise server_error(exc, "x") from exc

    return app


class TestRequestId(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(_app(), raise_server_exceptions=False)

    def test_every_answer_carries_a_new_id(self) -> None:
        first = self.client.get("/ok", headers={"X-Request-ID": "mine"})
        second = self.client.get("/ok")
        ids = [r.headers["X-Request-ID"] for r in (first, second)]
        for one in ids:
            self.assertRegex(one, r"^[0-9a-f]{8}$")
        self.assertNotEqual(*ids)
        # The code handling the request sees the same one.
        self.assertEqual(first.json()["id"], ids[0])
        self.assertEqual(request_id(), "-")

    def test_a_crash_is_logged_under_the_id_it_answered_with(self) -> None:
        with self.assertLogs("wcda.requests", "ERROR") as logs:
            response = self.client.get("/boom")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.json(), {"detail": "Something went wrong."})
        line = "\n".join(logs.output)
        for part in (response.headers["X-Request-ID"], "GET", "/boom", "ValueError"):
            self.assertIn(part, line)

    def test_a_handled_server_error_names_the_id(self) -> None:
        with (
            self.assertLogs("wcda.routes", "ERROR") as routes,
            self.assertLogs("wcda.requests", "ERROR") as requests,
        ):
            response = self.client.get("/handled")
        self.assertEqual(response.json(), {"detail": "Could not x."})
        for logs in (routes, requests):
            self.assertIn(response.headers["X-Request-ID"], logs.output[0])

    def test_the_logged_path_has_no_query(self) -> None:
        for path in ("/boom", "/handled"):
            with self.assertLogs("wcda", "ERROR") as logs:
                self.client.get(f"{path}?email=a@b.c")
            self.assertNotIn("a@b.c", "\n".join(logs.output))

    def test_the_real_app_has_them(self) -> None:
        response = TestClient(real_app).get("/healthz")
        self.assertRegex(response.headers["X-Request-ID"], r"^[0-9a-f]{8}$")


if __name__ == "__main__":
    unittest.main()
