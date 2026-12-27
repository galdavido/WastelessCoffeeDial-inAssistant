"""Refuse a request body too big to be one of ours, before it is stored.

FastAPI writes an upload to /tmp before it looks at who sent it. Accounts mode
is reachable from the internet, so there the size is bounded first.
"""

from __future__ import annotations

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .auth import auth_mode

# Above the biggest real one: a bug report with three 8 MB screenshots.
MAX_BODY_BYTES = 30 * 1024 * 1024
_REFUSAL = "That is too much to upload at once."


class BodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or auth_mode() != "accounts":
            await self.app(scope, receive, send)
            return
        length = Headers(scope=scope).get("content-length", "")
        if length.isdigit() and int(length) > MAX_BODY_BYTES:
            refusal = JSONResponse({"detail": _REFUSAL}, status_code=413)
            await refusal(scope, receive, send)
            return

        read = 0

        async def counted() -> Message:
            # For a body that did not say how long it is.
            nonlocal read
            message = await receive()
            read += len(message.get("body", b""))
            if read > MAX_BODY_BYTES:
                # FastAPI's own, or it is answered as a form it could not read.
                raise HTTPException(status_code=413, detail=_REFUSAL)
            return message

        await self.app(scope, counted, send)
