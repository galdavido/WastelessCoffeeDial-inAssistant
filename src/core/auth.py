"""Request identity: which user a request's data is scoped to.

Three modes, selected by ``WCDA_AUTH_MODE``:

* ``single`` -- the default, and what the personal dev instance runs. Every
  request belongs to one implicit owner, ``WCDA_SINGLE_USER`` (default
  ``"owner"``). Behaviour is identical to the pre-multi-user app.
* ``tailscale`` -- the friends instance. It is reachable only through
  ``tailscale serve``, which authenticates the caller against the tailnet and
  sets the ``Tailscale-User-Login`` header, overriding anything the client
  sent. The owner is that header, lower-cased; a request without it did not
  come through Serve and is rejected.

* ``accounts`` -- people sign in with a code sent to their e-mail address, if
  ``WCDA_INVITED_EMAILS`` has it. The owner is ``acct:<account id>``.

Any other value stops startup. It must never fall back to ``single``, which on
a public server would hand every visitor the same account.

The ``tailscale`` mode trusts a header, so it is only safe while the process
is unreachable except via Serve (bind to loopback). ``warn_if_misconfigured``
logs that reminder at startup.
"""

from __future__ import annotations

import logging
import os

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from database.models import Account

from .accounts import COOKIE, normalise_email, owner_for, session_account
from .db_session import get_db

logger = logging.getLogger("wcda.auth")

DEFAULT_OWNER = "owner"

AUTH_MODES = frozenset({"single", "tailscale", "accounts"})
_MIN_SECRET_CHARS = 32
DEFAULT_MAIL_DAILY_CAP = 200
DEFAULT_AI_DAILY_CAP = 300

# Header set by `tailscale serve` from the authenticated tailnet identity.
_IDENTITY_HEADER = "Tailscale-User-Login"
# Accounts mode: whose data the page asking is showing. Never an identity.
_PAGE_OWNER_HEADER = "X-WCDA-Account"


def auth_mode() -> str:
    return os.getenv("WCDA_AUTH_MODE", "single").strip().lower() or "single"


def mail_daily_cap() -> int:
    """How many codes the whole server may send in a day."""
    return int(os.getenv("WCDA_MAIL_DAILY_CAP") or DEFAULT_MAIL_DAILY_CAP)


def ai_daily_cap() -> int:
    """How many times a day the whole server may ask the AI in accounts mode."""
    return int(os.getenv("WCDA_AI_DAILY_CAP") or DEFAULT_AI_DAILY_CAP)


def _invited() -> set[str] | None:
    """Who may use accounts mode; None is anyone. ValueError if it is unclear."""
    raw = os.getenv("WCDA_INVITED_EMAILS", "").strip()
    if raw == "*":
        return None
    emails = {normalise_email(part) for part in raw.split(",") if part.strip()}
    if not emails:
        raise ValueError("nobody is invited")
    return emails


def is_invited(email: str) -> bool:
    """Whether a normalised address may sign in, and stay signed in."""
    invited = _invited()
    return invited is None or email in invited


def check_auth_config() -> None:
    """Stop startup on a configuration that would let the wrong person in."""
    mode = auth_mode()
    if mode not in AUTH_MODES:
        raise RuntimeError(
            f"WCDA_AUTH_MODE={mode!r} is not one of {', '.join(sorted(AUTH_MODES))}"
        )
    if mode != "accounts":
        return
    if len(os.getenv("WCDA_AUTH_SECRET", "")) < _MIN_SECRET_CHARS:
        raise RuntimeError(
            f"accounts mode needs WCDA_AUTH_SECRET, {_MIN_SECRET_CHARS}+ characters"
        )
    mail = os.getenv("WCDA_MAIL") or "smtp"
    if mail not in {"smtp", "log"}:
        raise RuntimeError(f"WCDA_MAIL={mail!r} is neither 'smtp' nor 'log'")
    if mail == "smtp" and not (
        os.getenv("WCDA_SMTP_HOST") and os.getenv("WCDA_MAIL_FROM")
    ):
        raise RuntimeError("accounts mode needs WCDA_SMTP_HOST and WCDA_MAIL_FROM")
    for name, read in (
        ("WCDA_MAIL_DAILY_CAP", mail_daily_cap),
        ("WCDA_AI_DAILY_CAP", ai_daily_cap),
    ):
        try:
            cap = read()
        except ValueError:
            cap = 0
        if cap < 1:
            raise RuntimeError(f"{name} must be a whole number above 0")
    try:
        _invited()
    except ValueError as exc:
        raise RuntimeError(
            "accounts mode needs WCDA_INVITED_EMAILS: addresses with commas "
            "between them, or * to let anyone in"
        ) from exc


def single_user_owner() -> str:
    """The owner every request maps to in ``single`` mode."""
    return os.getenv("WCDA_SINGLE_USER", DEFAULT_OWNER).strip().lower() or DEFAULT_OWNER


def accounts_only() -> None:
    """FastAPI dependency: this route does not exist in the other modes."""
    if auth_mode() != "accounts":
        raise HTTPException(status_code=404, detail="Not Found")


def invited_account(db: Session, token: str) -> Account | None:
    """Whose session this is, while they are still invited."""
    account = session_account(db, token)
    return account if account and is_invited(account.email) else None


def current_account(request: Request, db: Session = Depends(get_db)) -> Account:
    """FastAPI dependency: the signed-in account. Accounts mode only."""
    token = request.cookies.get(COOKIE)
    account = invited_account(db, token) if token else None
    if account is None:
        raise HTTPException(status_code=401, detail="Sign in to continue.")
    # Tabs share the cookie, so a page can outlive the sign-in it came from.
    # It says whose it is; what is on it must not be saved to anyone else.
    page_owner = request.headers.get(_PAGE_OWNER_HEADER)
    if page_owner and page_owner != owner_for(account.id):
        raise HTTPException(
            status_code=409,
            detail="Another account is signed in here now. Reload the page.",
        )
    return account


def get_owner(request: Request, db: Session = Depends(get_db)) -> str:
    """FastAPI dependency: the owner a request's queries must be scoped to.

    Only accounts mode uses ``db``.
    """
    mode = auth_mode()
    if mode == "tailscale":
        login = (request.headers.get(_IDENTITY_HEADER) or "").strip().lower()
        if not login:
            # Serve fills this header for tailnet users, including external users
            # who accepted a node share -- but never for *tagged* devices, which
            # is the likeliest reason a friend who is plainly "on the tailnet"
            # still lands here. Say so, rather than just "no identity".
            raise HTTPException(
                status_code=401,
                detail=(
                    "Tailscale did not identify you. Open this app at its "
                    "https://...ts.net address rather than by IP, and check you "
                    "are signed in to Tailscale. Devices joined with a tag are "
                    "not given an identity and cannot sign in here."
                ),
            )
        return login
    if mode == "accounts":
        return owner_for(current_account(request, db).id)
    if mode != "single":
        raise HTTPException(status_code=500, detail="Sign-in is misconfigured.")
    return single_user_owner()


def warn_if_misconfigured() -> None:
    """Log a loud reminder when identity rests on the network boundary."""
    if auth_mode() == "tailscale":
        logger.warning(
            "WCDA_AUTH_MODE=tailscale: the %s header is trusted as the user "
            "identity. This process MUST be reachable only via `tailscale serve` "
            "(bound to loopback) or the header can be spoofed.",
            _IDENTITY_HEADER,
        )
