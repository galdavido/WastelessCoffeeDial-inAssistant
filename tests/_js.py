"""Run pieces of the frontend's JavaScript in node, without a browser.

The PWA has no build step and no modules, so a piece is cut out of its file by
name, together with whatever it needs, and run beside stand-ins for the rest.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any

STATIC = Path(__file__).resolve().parents[1] / "src/web/static"


def source(file: str) -> str:
    return (STATIC / file).read_text(encoding="utf-8")


def cut(file: str, *names: str) -> str:
    """The top-level functions and constants called ``names``."""
    text = source(file)
    pieces: list[str] = []
    for name in names:
        found = re.search(
            rf"^(?:async )?function {re.escape(name)}\(.*?^}}$"
            rf"|^const {re.escape(name)} = [^\n]*;(?: *//[^\n]*)?$"
            rf"|^const {re.escape(name)} = .*?^[\]}})]+;$",
            text,
            re.DOTALL | re.MULTILINE,
        )
        if found is None:
            raise AssertionError(f"{name} is not in {file} any more")
        pieces.append(found.group())
    return "\n".join(pieces)


def run_js(script: str, expression: str, **env: str) -> Any:
    """The value of ``expression``, awaited, after ``script`` has run."""
    node = shutil.which("node")
    if node is None:
        if os.getenv("CI"):
            raise AssertionError("CI must have node")
        raise unittest.SkipTest("node not available")
    done = subprocess.run(
        [node, "-"],
        input=f"{script}\n(async () => console.log(JSON.stringify(await ({expression}))))()"
        ".catch((e) => { console.error(e); process.exit(1); });",
        capture_output=True,
        text=True,
        env={**os.environ, **env},
    )
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)
