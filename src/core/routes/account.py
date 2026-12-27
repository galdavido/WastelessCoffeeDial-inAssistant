"""Signing in with a code sent by e-mail, and leaving again with your data.

Accounts mode only: in the other modes every route here is a 404, so the
history on the dev and friends instances cannot be deleted through them.
"""

from __future__ import annotations

import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from database.models import Account

from ..account_data import delete_account, export_data, stream_export
from ..accounts import (
    COOKIE,
    end_session,
    get_or_create_account,
    normalise_email,
    owner_for,
    start_session,
)
from ..api_schemas import CodeSentOut, StatusOut
from ..auth import accounts_only, current_account, is_invited
from ..auth_codes import TooManyCodes, issue_code, redeem_code
from ..bug_reports import export_screenshots
from ..db_session import get_db
from ..housekeeping import sweep_soon
from ..mailer import MailError, Purpose
from ..uploads import owned_photos
from ..web_schemas import CodeInput, EmailInput
from .common import server_error

router = APIRouter(dependencies=[Depends(accounts_only)])

# The longest browsers allow. The server decides when a session really ends.
_COOKIE_MAX_AGE_S = 400 * 24 * 3600


def _wait_message(seconds: int) -> str:
    if seconds <= 60:
        return f"We have just sent a code. You can ask for another in {seconds} s."
    minutes = -(-seconds // 60)
    wait = f"{minutes} minutes" if minutes <= 90 else f"{-(-minutes // 60)} hours"
    return f"Too many codes were asked for. Try again in {wait}."


def _send(db: Session, request: Request, email: str, purpose: Purpose) -> str:
    # The peer address only. Behind a proxy, uvicorn fills it in from the
    # proxy it is told to trust; a header read here could be made up.
    ip = request.client.host if request.client else None
    try:
        return issue_code(db, email, ip, purpose)
    except TooManyCodes as exc:
        raise HTTPException(
            status_code=429,
            detail=_wait_message(exc.retry_after_s),
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from exc
    except MailError as exc:
        raise HTTPException(
            status_code=502, detail="Could not send the e-mail. Try again."
        ) from exc


def _bad_code() -> HTTPException:
    return HTTPException(status_code=400, detail="That code is wrong or has expired.")


def _redeem(db: Session, body: CodeInput, purpose: Purpose) -> str:
    email = redeem_code(db, body.challenge_id, body.code, purpose)
    if email is None:
        raise _bad_code()
    return email


def _clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")


@router.post("/api/auth/code", response_model=CodeSentOut)
def send_sign_in_code(
    body: EmailInput, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Says the same whether or not the address is invited or has an account."""
    try:
        email = normalise_email(body.email)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="Enter a valid e-mail address."
        ) from exc
    if not is_invited(email):
        return {"challenge_id": secrets.token_urlsafe(24)}  # which no code opens
    return {"challenge_id": _send(db, request, email, "sign_in")}


@router.post("/api/auth/verify", response_model=StatusOut)
def sign_in(
    body: CodeInput, response: Response, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Signs in, creating the account the first time."""
    email = _redeem(db, body, "sign_in")
    if not is_invited(email):  # taken off the list since the code was sent
        raise _bad_code()
    account = get_or_create_account(db, email)
    response.set_cookie(
        COOKIE,
        start_session(db, account),
        max_age=_COOKIE_MAX_AGE_S,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    return {"status": "signed_in"}


@router.post("/api/auth/sign-out", response_model=StatusOut)
def sign_out(
    request: Request, response: Response, db: Session = Depends(get_db)
) -> dict[str, str]:
    token = request.cookies.get(COOKIE)
    if token:
        end_session(db, token)
    _clear_cookie(response)
    return {"status": "signed_out"}


@router.get("/api/account/export", response_class=StreamingResponse)
def export_account(
    account: Account = Depends(current_account), db: Session = Depends(get_db)
) -> StreamingResponse:
    """Everything the account has, as a ZIP: data.json and every picture."""
    owner = owner_for(account.id)
    return StreamingResponse(
        stream_export(
            export_data(db, account), owned_photos(db, owner), export_screenshots(owner)
        ),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="barista-ai-data.zip"'},
    )


@router.post("/api/account/delete-code", response_model=CodeSentOut)
def send_delete_code(
    request: Request,
    account: Account = Depends(current_account),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Deleting asks for a new code, so that an unlocked phone is not enough."""
    return {"challenge_id": _send(db, request, account.email, "delete")}


@router.delete("/api/account", response_model=StatusOut)
def remove_account(
    body: CodeInput,
    response: Response,
    account: Account = Depends(current_account),
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Delete the account and everything in it, at once and for good."""
    if _redeem(db, body, "delete") != account.email:
        raise _bad_code()
    try:
        delete_account(db, account)
    except Exception as exc:
        raise server_error(exc, "delete the account") from exc
    sweep_soon()
    _clear_cookie(response)
    return {"status": "deleted"}
