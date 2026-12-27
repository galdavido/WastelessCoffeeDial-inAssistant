"""Refuse a request body too big to be one of ours, before it is stored or parsed.

FastAPI reads the whole body before it looks at who sent it: a form goes to
/tmp, and JSON to memory at many times its size. Accounts mode is reachable from
the internet, so there the size is bounded first, and only somebody signed in
may upload at all.
"""

from __future__ import annotations

import asyncio

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from database.database import SessionLocal

from .accounts import COOKIE
from .auth import auth_mode, invited_account

MAX_BODY_BYTES = 256 * 1024
# Above the biggest real upload: a bug report with three 8 MB screenshots.
MAX_UPLOAD_BODY_BYTES = 30 * 1024 * 1024
_UPLOADS = frozenset({"/api/analyze", "/api/reports"})
_REFUSAL = "That is too much to upload at once."
_DISCARD_S = 60


def _signed_in(token: str | None) -> bool:
    if not token:
        return False
    with SessionLocal() as db:
        return invited_account(db, token) is not None


async def _discard(receive: Receive) -> None:
    """Take in what is still coming and keep none of it.

    An answer in the middle of an upload often reaches a browser as a lost
    connection instead of as the answer.
    """
    left = MAX_UPLOAD_BODY_BYTES
    more = True
    try:
        async with asyncio.timeout(_DISCARD_S):
            while more and left > 0:
                message = await receive()
                left -= len(message.get("body", b""))
                more = message.get("more_body", False)
    except TimeoutError:
        pass


class BodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or auth_mode() != "accounts":
            await self.app(scope, receive, send)
            return

        async def refuse(status: int, detail: str) -> None:
            await _discard(receive)
            await JSONResponse({"detail": detail}, status)(scope, receive, send)

        most = MAX_BODY_BYTES
        if scope["path"] in _UPLOADS:
            token = HTTPConnection(scope).cookies.get(COOKIE)
            if not await run_in_threadpool(_signed_in, token):
                await refuse(401, "Sign in to continue.")
                return
            most = MAX_UPLOAD_BODY_BYTES
        length = Headers(scope=scope).get("content-length", "")
        if length.isdigit() and int(length) > most:
            await refuse(413, _REFUSAL)
            return

        read = 0

        async def counted() -> Message:
            # For a body that did not say how long it is.
            nonlocal read
            message = await receive()
            read += len(message.get("body", b""))
            if read > most:
                # FastAPI's own, or it is answered as a form it could not read.
                raise HTTPException(status_code=413, detail=_REFUSAL)
            return message

        await self.app(scope, counted, send)
