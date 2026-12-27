"""Accounts and the sessions that keep people signed in to them."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from database.models import Account, AuthSession

COOKIE = "__Host-wcda_session"
SESSION_LIFETIME = timedelta(days=90)
_REFRESH_AFTER = timedelta(days=1)
OWNER_PREFIX = "acct:"

_MAX_EMAIL_CHARS = 254
# Plain addresses only. The rarer legal forms -- comments, quotes, a name in
# front -- would let one inbox be written as any number of different addresses,
# each with a limit of its own.
_LABEL = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
_EMAIL_RE = re.compile(rf"[a-z0-9.!#$%&'*+/=?^_`{{|}}~-]+@{_LABEL}(\.{_LABEL})+")


def normalise_email(raw: str) -> str:
    email = raw.strip().lower()
    if len(email) > _MAX_EMAIL_CHARS or not _EMAIL_RE.fullmatch(email):
        raise ValueError("not an e-mail address")
    return email


def owner_for(account_id: str) -> str:
    """The `owner` of everything this account has."""
    return f"{OWNER_PREFIX}{account_id}"


def get_or_create_account(db: Session, email: str) -> Account:
    db.execute(
        insert(Account)
        .values(id=str(uuid.uuid4()), email=email, created_at=datetime.now(UTC))
        .on_conflict_do_nothing(index_elements=[Account.email])
    )
    db.commit()
    return db.execute(select(Account).where(Account.email == email)).scalar_one()


def _hash(token: str) -> str:
    # The token is 256 random bits, so a plain hash cannot be guessed back.
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(db: Session, account: Account) -> str:
    """The token for the browser to keep; only its hash is stored."""
    token = secrets.token_urlsafe(32)
    now = datetime.now(UTC)
    db.add(
        AuthSession(
            token_hash=_hash(token),
            account_id=account.id,
            created_at=now,
            last_seen_at=now,
            expires_at=now + SESSION_LIFETIME,
        )
    )
    db.commit()
    return token


def session_account(db: Session, token: str) -> Account | None:
    """Whose session this is, or None. Using it keeps it alive."""
    now = datetime.now(UTC)
    session = db.get(AuthSession, _hash(token))
    if session is None or session.expires_at <= now:
        return None
    account = db.get(Account, session.account_id)
    if now - session.last_seen_at > _REFRESH_AFTER:
        session.last_seen_at = now
        session.expires_at = now + SESSION_LIFETIME
        db.commit()
    return account


def end_session(db: Session, token: str) -> None:
    db.execute(delete(AuthSession).where(AuthSession.token_hash == _hash(token)))
    db.commit()
