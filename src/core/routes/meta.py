"""The app shell, and the routes that answer "what is running, and for whom?"."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ai.suggestion import suggestion_enabled

from ..api_schemas import VersionOut, WhoamiOut
from ..auth import auth_mode, current_account, get_owner
from ..bug_reports import contact_email, reports_to
from ..db_session import get_db
from ..engine import ENGINE_VERSION
from .common import STATIC_DIR, sound_timer_enabled

_CACHE_VERSION_RE = re.compile(r"const CACHE\s*=\s*'wcda-v(\d+)'")


def read_asset_version(static_dir: str) -> int | None:
    """The shipped bundle version, parsed from sw.js.

    sw.js's CACHE constant is the one hand-authored version number in the
    project; everything else derives from it. Returns None rather than a guess
    when it cannot be read, so the client shows no update prompt instead of a
    false one.
    """
    try:
        text = (Path(static_dir) / "sw.js").read_text(encoding="utf-8")
    except OSError:
        return None
    match = _CACHE_VERSION_RE.search(text)
    return int(match.group(1)) if match else None


router = APIRouter()

# Parsed once at startup: the prod container is read-only, so the file cannot
# change under a running process, and this keeps it off the request path.
_ASSET_VERSION = read_asset_version(str(STATIC_DIR))


@router.get("/", include_in_schema=False)
def root() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@router.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/sw.js", include_in_schema=False)
def service_worker() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={
            "Service-Worker-Allowed": "/",
            "Cache-Control": "no-cache, no-store, must-revalidate",
        },
    )


@router.get("/api/version", response_model=VersionOut)
def get_version() -> dict[str, Any]:
    """What the server is currently serving.

    The client compares this against the version its own bundle was loaded
    with, so the user can tell whether a deploy actually reached their phone
    or they are looking at a cached one.
    """
    return {
        "asset_version": _ASSET_VERSION,
        "engine_version": ENGINE_VERSION,
        "ai_suggestion": suggestion_enabled(),
        "sound_timer": sound_timer_enabled(),
        "auth_mode": auth_mode(),
        "bug_reports": reports_to() is not None,
        "contact_email": contact_email(),
    }


@router.get("/api/whoami", response_model=WhoamiOut)
def whoami(
    request: Request,
    owner: str = Depends(get_owner),
    db: Session = Depends(get_db),
) -> dict[str, str | None]:
    """Who the server thinks you are, and how it decided.

    Deliberately the one user-scoped route that touches no database (accounts
    mode aside, where identity itself lives in one): when a
    friend reports "it says I'm not signed in", this separates a Tailscale
    identity problem (401 here) from an app problem (200 here, trouble
    elsewhere) in a single request.
    """
    mode = auth_mode()
    email = current_account(request, db).email if mode == "accounts" else None
    return {"owner": owner, "auth_mode": mode, "email": email}
