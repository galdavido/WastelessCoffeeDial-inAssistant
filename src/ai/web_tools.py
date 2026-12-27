"""Pages from the web and a local model to read them, without Google.

A self-hosted SearXNG finds the pages and a small model in Ollama reads them.
Both lookups (coffees and gear) are built on this; what they believe is theirs.

Every page is somebody else's: it is fetched only from public addresses, read up
to a limit, and handled as data.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
import urllib.request
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode, urlsplit

logger = logging.getLogger("wcda.lookup")

# Measured 2026-12-27 on six real coffees: 4-9 s a page on a 4 GB GPU, and fewer
# misreadings than gemma3:4b.
DEFAULT_MODEL = "qwen3:4b"
MAX_PAGE_BYTES = 2_000_000
PAGE_TIMEOUT_S = 12
MODEL_TIMEOUT_S = 180
# The first run downloads the model, 2.5 GB.
PULL_TIMEOUT_S = 3600
# Search engines block an address that asks too fast.
SEARCH_PAUSE_S = 5.0

# Held while a batch of pages is read: the two lookups share one small GPU, and
# each unloads the model when it is done.
model_lock = threading.Lock()

_USER_AGENT = "Mozilla/5.0 (compatible; coffee-lookup/1.0)"


class LookupUnavailable(Exception):
    """The search or the local model did not answer: try again another night."""


class EnginesRefused(LookupUnavailable):
    """SearXNG answered, but every engine behind it turned the query away."""


# --- Pages -------------------------------------------------------------------


def site_of(url: str) -> str:
    """The site a page belongs to, so one shop never counts as two sources."""
    return ".".join((urlsplit(url).hostname or "").split(".")[-2:])


@dataclass
class Page:
    url: str
    title: str
    text: str


class _TextParser(HTMLParser):
    _SKIP = frozenset(("script", "style", "noscript", "svg"))
    _BLOCK = frozenset(
        ("p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "td", "dd", "section")
    )

    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.title: list[str] = []
        self._skipping = 0
        self._heading: str | None = None

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in ("title", "h1"):
            self._heading = tag
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP and self._skipping:
            self._skipping -= 1
        elif tag == self._heading:
            self._heading = None
            self.title.append(" ")
        if tag in self._BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skipping:
            return
        self.parts.append(data)
        if self._heading:
            self.title.append(data)


def parse_page(url: str, markup: str) -> Page:
    parser = _TextParser()
    parser.feed(markup)
    text = re.sub(r"[ \t\xa0]+", " ", "".join(parser.parts))
    return Page(url, "".join(parser.title), re.sub(r"\s*\n\s*", "\n", text).strip())


def require_public(url: str) -> None:
    """Refuse a URL that is not plain web on a public address.

    Search results choose these URLs, and this process sits on the same network
    as the database and the home LAN.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("not a web address")
    if parts.port not in (None, 80, 443):
        raise ValueError("unusual port")
    for info in socket.getaddrinfo(parts.hostname, None):
        if not ipaddress.ip_address(info[4][0]).is_global:
            raise ValueError("not a public address")


class _PublicRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
    ) -> Any:
        require_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_page(url: str) -> Page | None:
    """The page, or None when it cannot be read. One bad page is not an error."""
    try:
        require_public(url)
        opener = urllib.request.build_opener(_PublicRedirects())
        request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
        with opener.open(request, timeout=PAGE_TIMEOUT_S) as response:
            if "html" not in response.headers.get("Content-Type", ""):
                return None
            charset = response.headers.get_content_charset() or "utf-8"
            body = response.read(MAX_PAGE_BYTES)
        return parse_page(url, body.decode(charset, "ignore"))
    except Exception as exc:
        logger.info("skipped %s: %s", url, exc)
        return None


# --- The two services --------------------------------------------------------


def _base(env: str) -> str:
    return os.environ.get(env, "").strip().rstrip("/")


def lookup_configured() -> bool:
    return bool(_base("WCDA_SEARXNG_URL") and _base("WCDA_OLLAMA_URL"))


def _json(url: str, body: dict[str, Any] | None, timeout: float) -> Any:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except (OSError, ValueError) as exc:
        raise LookupUnavailable(f"{url}: {exc}") from exc


def search_web(query: str) -> list[str]:
    """The addresses of the first few results."""
    params = urlencode({"q": query, "format": "json"})
    found = _json(f"{_base('WCDA_SEARXNG_URL')}/search?{params}", None, 40)
    results = [r["url"] for r in found.get("results", []) if r.get("url")]
    time.sleep(SEARCH_PAUSE_S)
    if not results and found.get("unresponsive_engines"):
        raise EnginesRefused("every search engine refused to answer")
    return results[:6]


def _model() -> str:
    return os.environ.get("WCDA_LOOKUP_MODEL", "").strip() or DEFAULT_MODEL


def prepare_model() -> None:
    """Download the model if this is the first run."""
    base = _base("WCDA_OLLAMA_URL")
    held = {m["name"] for m in _json(f"{base}/api/tags", None, 20).get("models", [])}
    if _model() not in held:
        logger.info("downloading %s", _model())
        body = {"model": _model(), "stream": False}
        if _json(f"{base}/api/pull", body, PULL_TIMEOUT_S).get("status") != "success":
            raise LookupUnavailable(f"could not download {_model()}")


def release_model() -> None:
    """Free the memory now rather than after Ollama's idle timeout."""
    try:
        body = {"model": _model(), "keep_alive": 0}
        _json(f"{_base('WCDA_OLLAMA_URL')}/api/generate", body, 30)
    except LookupUnavailable as exc:
        logger.info("model not released: %s", exc)


def ask_model(prompt: str, schema: dict[str, Any]) -> str:
    """The model's answer, JSON in the shape of ``schema`` if all went well."""
    answer = _json(
        f"{_base('WCDA_OLLAMA_URL')}/api/chat",
        {
            "model": _model(),
            "stream": False,
            "think": False,
            "format": schema,
            "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 300},
            "messages": [{"role": "user", "content": prompt}],
        },
        MODEL_TIMEOUT_S,
    )
    try:
        return str(answer["message"]["content"])
    except (KeyError, TypeError):
        return ""
