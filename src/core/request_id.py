"""An id for every request, so that a tester's report leads to the log.

The answer carries it as ``X-Request-ID`` and the app keeps it with a report.
Whatever the server logs about a request that failed names the same id. It is
in those messages rather than in the log format, because alembic.ini replaces
the log handlers when the migrations run.
"""

from __future__ import annotations

import logging
import secrets
from contextvars import ContextVar

from fastapi import FastAPI, Request
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import JSONResponse, Response

logger = logging.getLogger("wcda.requests")

HEADER = "X-Request-ID"

_current: ContextVar[str] = ContextVar("request_id", default="-")


def request_id() -> str:
    """The id of the request being handled, or "-" outside one."""
    return _current.get()


def install_request_ids(app: FastAPI) -> None:
    """Call after the other middleware is added, so that this one is outermost."""

    @app.middleware("http")
    async def give_an_id(  # pyright: ignore[reportUnusedFunction]
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        given = secrets.token_hex(4)
        request.state.request_id = given
        token = _current.set(given)
        try:
            response = await call_next(request)
        finally:
            _current.reset(token)
        response.headers[HEADER] = given
        if response.status_code >= 500:
            # The path only: a query can hold what somebody typed.
            logger.error(
                "[%s] %s %r answered %d",
                given,
                request.method,
                request.url.path,
                response.status_code,
            )
        return response

    async def crashed(request: Request, exc: Exception) -> Response:
        # An exception nobody caught goes past the middleware above.
        given = str(getattr(request.state, "request_id", "-"))
        logger.error(
            "[%s] %s %r crashed", given, request.method, request.url.path, exc_info=exc
        )
        return JSONResponse(
            {"detail": "Something went wrong."},
            status_code=500,
            headers={HEADER: given},
        )

    app.add_exception_handler(Exception, crashed)
