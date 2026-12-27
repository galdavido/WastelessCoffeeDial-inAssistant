"""Signing in and out with a code sent by e-mail. Accounts mode only."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from ..accounts import COOKIE, end_session, get_or_create_account, start_session
from ..api_schemas import CodeSentOut, StatusOut
from ..auth import accounts_only
from ..auth_codes import TooManyCodes, issue_code, normalise_email, redeem_code
from ..db_session import get_db
from ..mailer import MailError, Purpose
from ..web_schemas import CodeInput, EmailInput

router = APIRouter(dependencies=[Depends(accounts_only)])

# The longest browsers allow. The server decides when a session really ends.
_COOKIE_MAX_AGE_S = 400 * 24 * 3600


def _send(db: Session, request: Request, email: str, purpose: Purpose) -> str:
    # The peer address only. Behind a proxy, uvicorn fills it in from the
    # proxy it is told to trust; a header read here could be made up.
    ip = request.client.host if request.client else None
    try:
        return issue_code(db, email, ip, purpose)
    except TooManyCodes as exc:
        raise HTTPException(
            status_code=429,
            detail="Too many codes were asked for. Wait a little and try again.",
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from exc
    except MailError as exc:
        raise HTTPException(
            status_code=502, detail="Could not send the e-mail. Try again."
        ) from exc


def _redeem(db: Session, body: CodeInput, purpose: Purpose) -> str:
    email = redeem_code(db, body.challenge_id, body.code, purpose)
    if email is None:
        raise HTTPException(
            status_code=400, detail="That code is wrong or has expired."
        )
    return email


def _clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="lax")


@router.post("/api/auth/code", response_model=CodeSentOut)
def send_sign_in_code(
    body: EmailInput, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    """Says the same whether or not the address has an account."""
    try:
        email = normalise_email(body.email)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="Enter a valid e-mail address."
        ) from exc
    return {"challenge_id": _send(db, request, email, "sign_in")}


@router.post("/api/auth/verify", response_model=StatusOut)
def sign_in(
    body: CodeInput, response: Response, db: Session = Depends(get_db)
) -> dict[str, str]:
    """Signs in, creating the account the first time."""
    account = get_or_create_account(db, _redeem(db, body, "sign_in"))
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
