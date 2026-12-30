"""Reading pages that strangers can choose: none may hold the app up."""

from __future__ import annotations

import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from unittest.mock import patch

from ai import web_tools
from ai.web_tools import (
    EnginesRefused,
    LookupUnavailable,
    ask_model,
    fetch_page,
    parse_page,
    prepare_model,
    release_model,
    require_public,
    search_web,
)


class TestParsing(unittest.TestCase):
    def test_lines_and_spaces(self) -> None:
        page = parse_page(
            "https://a.com",
            "<title>A  grinder</title><p> 8 \xa0 microns\n\n per click </p><p>x",
        )
        self.assertEqual(page.text, "A grinder\n8 microns\nper click\nx")

    def test_no_page_takes_long_to_read(self) -> None:
        """`re` lets no other thread run, so a slow page stops the whole app.

        These took five seconds at a fiftieth of the largest page allowed, and
        four times that at twice the size.
        """
        for piece in ("\f", "\u2003", " \t", "\n", "<", "<a ", "<!--", "&", "<p>"):
            with self.subTest(piece=piece):
                began = time.monotonic()
                parse_page("https://a.com", "x" + piece * 40_000 + "x")
                self.assertLess(time.monotonic() - began, 1)


class _Quiet(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass


class _Dripping(_Quiet):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        try:
            for _ in range(100):
                self.wfile.write(b"x")
                self.wfile.flush()
                time.sleep(0.1)
        except OSError:
            pass


class _Site(_Quiet):
    asked: list[str] = []

    def do_GET(self) -> None:
        self.asked.append(self.path)
        if self.path.startswith("/to?"):
            self.send_response(302)
            self.send_header("Location", self.path.removeprefix("/to?"))
            self.end_headers()
            return
        kind = "application/pdf" if self.path == "/pdf" else "text/html"
        self.send_response(200)
        self.send_header("Content-Type", f"{kind}; charset=iso-8859-2")
        self.end_headers()
        self.wfile.write("<title>Kávé</title><p>Pörkölő".encode("iso-8859-2"))


class ServerTestCase(unittest.TestCase):
    def serve(self, handler: type[BaseHTTPRequestHandler]) -> str:
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        return f"http://127.0.0.1:{server.server_port}"


class TestFetching(ServerTestCase):
    def setUp(self) -> None:
        _Site.asked = []

    def test_a_page_is_read_in_its_own_character_set(self) -> None:
        site = self.serve(_Site)
        with patch.object(web_tools, "require_public"):
            page = fetch_page(f"{site}/coffee")
        assert page is not None
        self.assertEqual((page.title.strip(), page.text), ("Kávé", "Kávé\nPörkölő"))

    def test_what_is_not_a_page_is_passed_over(self) -> None:
        site = self.serve(_Site)
        with patch.object(web_tools, "require_public"):
            self.assertIsNone(fetch_page(f"{site}/pdf"))
            self.assertIsNone(fetch_page("http://127.0.0.1:1/nobody-home"))

    def test_a_private_address_is_never_asked(self) -> None:
        site = self.serve(_Site)
        self.assertIsNone(fetch_page(f"{site}/coffee"))
        self.assertEqual(_Site.asked, [])

    def test_a_public_page_cannot_send_it_to_a_private_address(self) -> None:
        """The database and the home LAN are one redirect away otherwise."""
        site = self.serve(_Site)

        def only_the_first(url: str) -> None:
            if "/to?" not in url:
                require_public(url)

        with patch.object(web_tools, "require_public", only_the_first):
            self.assertIsNone(fetch_page(f"{site}/to?/secret"))
        self.assertEqual(_Site.asked, ["/to?/secret"])
        # The same redirect is followed where the address is allowed.
        with patch.object(web_tools, "require_public"):
            self.assertIsNotNone(fetch_page(f"{site}/to?/moved"))

    def test_a_page_that_never_ends_is_left(self) -> None:
        site = self.serve(_Dripping)
        with (
            patch.object(web_tools, "require_public"),
            patch.object(web_tools, "PAGE_TOTAL_S", 0.5, create=True),
        ):
            began = time.monotonic()
            page = fetch_page(f"{site}/")
        self.assertIsNone(page)
        self.assertLess(time.monotonic() - began, 3)


class _Services(_Quiet):
    """SearXNG and Ollama, answering from a table; None is a crash."""

    answers: dict[str, Any] = {}
    asked: list[tuple[str, Any]] = []

    def _answer(self, body: Any) -> None:
        path = self.path.split("?")[0]
        self.asked.append((path, body))
        answer = self.answers.get(path)
        self.send_response(500 if answer is None else 200)
        self.end_headers()
        self.wfile.write(json.dumps(answer).encode())

    def do_GET(self) -> None:
        self._answer(None)

    def do_POST(self) -> None:
        length = int(self.headers["Content-Length"])
        self._answer(json.loads(self.rfile.read(length)))


class TestTheTwoServices(ServerTestCase):
    def setUp(self) -> None:
        _Services.answers, _Services.asked = {}, []
        base = self.serve(_Services)
        for patcher in (
            patch.dict(
                os.environ,
                {
                    "WCDA_SEARXNG_URL": base,
                    "WCDA_OLLAMA_URL": f"{base}/",
                    "WCDA_LOOKUP_MODEL": "tiny:1b",
                },
            ),
            patch.object(web_tools, "SEARCH_PAUSE_S", 0),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_search_gives_the_first_six_addresses(self) -> None:
        results = [{"url": f"https://a.hu/{n}"} for n in range(9)]
        _Services.answers["/search"] = {"results": [{"title": "no url"}, *results]}
        self.assertEqual(search_web("kávé"), [f"https://a.hu/{n}" for n in range(6)])

    def test_nothing_found_is_not_the_same_as_being_refused(self) -> None:
        _Services.answers["/search"] = {"results": []}
        self.assertEqual(search_web("x"), [])
        _Services.answers["/search"] = {
            "results": [],
            "unresponsive_engines": [["google", "CAPTCHA"]],
        }
        with self.assertRaises(EnginesRefused):
            search_web("x")

    def test_a_service_that_is_down_is_reported_as_such(self) -> None:
        for call in (
            lambda: search_web("x"),
            prepare_model,
            lambda: ask_model("x", {}),
        ):
            with self.assertRaises(LookupUnavailable):
                call()
        # Letting go of the model is a courtesy: it fails in silence.
        release_model()

    def test_the_model_is_downloaded_once(self) -> None:
        _Services.answers = {
            "/api/tags": {"models": [{"name": "other:1b"}]},
            "/api/pull": {"status": "success"},
        }
        prepare_model()
        self.assertEqual(
            _Services.asked[-1], ("/api/pull", {"model": "tiny:1b", "stream": False})
        )
        _Services.answers["/api/pull"] = {"status": "error"}
        with self.assertRaises(LookupUnavailable):
            prepare_model()
        _Services.answers["/api/tags"] = {"models": [{"name": "tiny:1b"}]}
        _Services.asked = []
        prepare_model()
        self.assertEqual([path for path, _ in _Services.asked], ["/api/tags"])

    def test_the_model_is_asked_for_the_shape_and_let_go_afterwards(self) -> None:
        _Services.answers = {
            "/api/chat": {"message": {"content": "{}"}},
            "/api/generate": {},
        }
        self.assertEqual(ask_model("Read this", {"type": "object"}), "{}")
        _, body = _Services.asked[-1]
        self.assertEqual(body["model"], "tiny:1b")
        self.assertEqual(body["format"], {"type": "object"})
        self.assertEqual(body["messages"][0]["content"], "Read this")
        release_model()
        self.assertEqual(
            _Services.asked[-1],
            ("/api/generate", {"model": "tiny:1b", "keep_alive": 0}),
        )

    def test_an_answer_without_a_message_is_an_empty_one(self) -> None:
        answers: tuple[Any, ...] = ({}, {"message": None}, [])
        for answer in answers:
            _Services.answers["/api/chat"] = answer
            self.assertEqual(ask_model("x", {}), "")


if __name__ == "__main__":
    unittest.main()
