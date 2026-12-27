"""Reading pages that strangers can choose: none may hold the app up."""

from __future__ import annotations

import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from ai import web_tools
from ai.web_tools import fetch_page, parse_page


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


class _Dripping(BaseHTTPRequestHandler):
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

    def log_message(self, format: str, *args: object) -> None:
        pass


class TestFetching(unittest.TestCase):
    def test_a_page_that_never_ends_is_left(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Dripping)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with (
            patch.object(web_tools, "require_public"),
            patch.object(web_tools, "PAGE_TOTAL_S", 0.5, create=True),
        ):
            began = time.monotonic()
            page = fetch_page(f"http://127.0.0.1:{server.server_port}/")
        self.assertIsNone(page)
        self.assertLess(time.monotonic() - began, 3)


if __name__ == "__main__":
    unittest.main()
