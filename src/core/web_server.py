from __future__ import annotations

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from core.admin_db import admin_enabled, warn_if_half_configured
from core.admin_routes import register_admin_routes
from core.auth import auth_mode, check_auth_config, warn_if_misconfigured
from core.bean_lookup import start_nightly
from core.body_limit import BodyLimit
from core.bug_reports import warn_if_reports_go_nowhere
from core.db_bootstrap import run_migrations, seed_baseline_equipment
from core.gear_lookup import start_gear_lookups
from core.housekeeping import start_housekeeping
from core.mailer import warn_if_logging_codes
from core.request_id import install_request_ids
from core.routes import register_routes
from core.routes.common import STATIC_DIR, sound_timer_enabled
from database.database import engine

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("wcda")
# Set here too: alembic.ini puts the root logger at WARNING when the migrations
# run, which would hide everything the app reports after startup.
logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    check_auth_config()
    # Which database this process is actually bound to, in plain sight. A
    # container that joins a second compose network can resolve a bare service
    # name like `db` to the wrong stack, and the app is perfectly happy serving
    # somebody else's data -- it just looks empty. Log it so that is a visible
    # fact in `docker logs` rather than something to deduce.
    logger.info("Database: %s", engine.url.render_as_string(hide_password=True))
    run_migrations()
    seed_baseline_equipment()
    warn_if_misconfigured()
    if auth_mode() == "accounts":
        warn_if_logging_codes()
        warn_if_reports_go_nowhere()
    warn_if_half_configured()
    nightly = start_nightly()
    gear_lookups = start_gear_lookups()
    housekeeping = start_housekeeping()
    logger.info("Startup complete.")
    yield
    for stop in (nightly, gear_lookups, housekeeping):
        if stop is not None:
            stop.set()


_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(self), microphone=(), geolocation=()",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; object-src 'none'; "
        "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
    ),
}


# Paths whose responses must be revalidated on every load. Without this the
# browser applies heuristic caching to /static/*, which can hand the service
# worker a stale app.js while style.css is fresh - a torn cache that renders
# the app incorrectly. "no-cache" still stores the file; the ETag makes the
# revalidation a cheap 304.
def _must_revalidate(path: str) -> bool:
    return path == "/" or path.startswith("/static/")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        response = await call_next(request)
        for header, value in _SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)
        if sound_timer_enabled():
            response.headers["Permissions-Policy"] = (
                "camera=(self), microphone=(self), geolocation=()"
            )
        if _must_revalidate(request.url.path):
            response.headers["Cache-Control"] = "no-cache"
        elif request.url.path.startswith("/api/"):
            # Somebody's own data: the next person at this browser must not get
            # it from a cache. A bag photo sets its own.
            response.headers.setdefault("Cache-Control", "no-store")
        return response


# No runtime schema or docs UI: the contract is the committed docs/openapi.json,
# written by core.openapi_export.
app = FastAPI(
    title="Wasteless Coffee Dial-in Assistant", lifespan=lifespan, openapi_url=None
)
# First, so innermost: from further out, its refusal would arrive wrapped in an
# ExceptionGroup and be answered as a form that could not be read.
app.add_middleware(BodyLimit)
app.add_middleware(SecurityHeadersMiddleware)
install_request_ids(app)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
register_routes(app)

# Only where this instance is pointed at another one's database, which is the
# dev instance and never the friends instance. Alembic and every ordinary route
# stay on the local engine regardless.
if admin_enabled():
    register_admin_routes(app, str(STATIC_DIR))


def main() -> None:
    import uvicorn

    host = os.getenv("WCDA_HOST", "127.0.0.1")
    port = int(os.getenv("WEB_PORT", "8080"))
    logger.info("Serving on http://%s:%d", host, port)
    uvicorn.run("core.web_server:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
