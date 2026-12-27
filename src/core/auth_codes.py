"""One-time codes: issue one by e-mail, limit how many, and check it.

A code belongs to a challenge, whose random id only the browser that asked for
it holds. So someone asking for codes for your address cannot use up your tries.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import os
import re
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, delete, func, select, true, update
from sqlalchemy.orm import Session

from database.models import AuthChallenge

from .auth import mail_daily_cap
from .mailer import MailError, Purpose, send_code

CODE_LIFETIME = timedelta(minutes=10)
MAX_ATTEMPTS = 5
PER_EMAIL_MINUTE = 1
PER_EMAIL_HOUR = 5
PER_IP_HOUR = 20

_MAX_EMAIL_CHARS = 254
# Plain addresses only. The rarer legal forms -- comments, quotes, a name in
# front -- would let one inbox be written as any number of different addresses,
# each with a limit of its own.
_LABEL = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
_EMAIL_RE = re.compile(rf"[a-z0-9.!#$%&'*+/=?^_`{{|}}~-]+@{_LABEL}(\.{_LABEL})+")
# Any fixed number: it makes "count, then insert" one step for the whole server.
_ISSUE_LOCK = 1_600_016


class TooManyCodes(Exception):
    def __init__(self, retry_after_s: int) -> None:
        super().__init__(f"try again in {retry_after_s} s")
        self.retry_after_s = retry_after_s


def normalise_email(raw: str) -> str:
    email = raw.strip().lower()
    if len(email) > _MAX_EMAIL_CHARS or not _EMAIL_RE.fullmatch(email):
        raise ValueError("not an e-mail address")
    return email


def _digest(*parts: str) -> str:
    key = os.environ["WCDA_AUTH_SECRET"].encode()
    return hmac.new(key, "\0".join(parts).encode(), hashlib.sha256).hexdigest()


def _network(ip: str | None) -> str:
    """The address to count against: one home has a whole IPv6 /64 to use."""
    try:
        address = ipaddress.ip_address(ip or "")
    except ValueError:
        return ip or "unknown"
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is None:
            return str(ipaddress.ip_network((address, 64), strict=False))
        address = address.ipv4_mapped
    return str(address)


def _enforce_limits(db: Session, email: str, ip_hash: str, now: datetime) -> None:
    # Under its digest too, where a deleted account leaves its codes.
    by_email = AuthChallenge.email.in_([email, _digest("email", email)])
    limits: tuple[tuple[ColumnElement[bool], timedelta, int], ...] = (
        (by_email, timedelta(minutes=1), PER_EMAIL_MINUTE),
        (by_email, timedelta(hours=1), PER_EMAIL_HOUR),
        (AuthChallenge.ip_hash == ip_hash, timedelta(hours=1), PER_IP_HOUR),
        (true(), timedelta(days=1), mail_daily_cap()),
    )
    wait = timedelta(0)
    for whose, window, allowed in limits:
        # With `allowed` codes in the window, there is room again once the
        # oldest of them leaves it.
        blocking = db.scalar(
            select(AuthChallenge.created_at)
            .where(whose, AuthChallenge.created_at > now - window)
            .order_by(AuthChallenge.created_at.desc())
            .offset(allowed - 1)
            .limit(1)
        )
        if blocking is not None:
            wait = max(wait, blocking + window - now)
    if wait > timedelta(0):
        raise TooManyCodes(int(wait.total_seconds()) + 1)


def issue_code(db: Session, email: str, ip: str | None, purpose: Purpose) -> str:
    """Mail a new code to a normalised address; the challenge to redeem it on."""
    challenge_id = secrets.token_urlsafe(24)
    code = f"{secrets.randbelow(1_000_000):06d}"
    ip_hash = _digest("ip", _network(ip))
    try:
        db.execute(select(func.pg_advisory_xact_lock(_ISSUE_LOCK)))
        now = datetime.now(UTC)
        _enforce_limits(db, email, ip_hash, now)
        db.add(
            AuthChallenge(
                id=challenge_id,
                purpose=purpose,
                email=email,
                code_hash=_digest("code", challenge_id, code),
                ip_hash=ip_hash,
                created_at=now,
                expires_at=now + CODE_LIFETIME,
            )
        )
        # Committed before the mail goes, so that nobody waits on a mail server.
        db.commit()
    except Exception:
        db.rollback()
        raise
    try:
        send_code(email, code, purpose)
    except MailError:
        db.execute(delete(AuthChallenge).where(AuthChallenge.id == challenge_id))
        db.commit()
        raise
    return challenge_id


def forget_address(db: Session, email: str) -> None:
    """Take an address off its codes, and end them. The caller commits.

    The rows stay for their 24 hours, as a digest: they are what the limits
    count, and deleting an account must not hand out a fresh allowance.
    """
    db.execute(
        update(AuthChallenge)
        .where(AuthChallenge.email == email)
        .values(email=_digest("email", email), used_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )


def redeem_code(
    db: Session, challenge_id: str, code: str, purpose: Purpose
) -> str | None:
    """The address the code was mailed to, or None if it is no good."""
    now = datetime.now(UTC)
    # Counting the try and checking there was one left is a single statement,
    # and its row lock makes parallel tries take turns.
    row = db.execute(
        update(AuthChallenge)
        .where(
            AuthChallenge.id == challenge_id,
            AuthChallenge.purpose == purpose,
            AuthChallenge.used_at.is_(None),
            AuthChallenge.expires_at > now,
            AuthChallenge.attempts < MAX_ATTEMPTS,
        )
        .values(attempts=AuthChallenge.attempts + 1)
        .returning(AuthChallenge.email, AuthChallenge.code_hash)
        .execution_options(synchronize_session=False)
    ).first()
    given = _digest("code", challenge_id, "".join(code.split()))
    good = row is not None and hmac.compare_digest(row.code_hash, given)
    if good:
        db.execute(
            update(AuthChallenge)
            .where(AuthChallenge.id == challenge_id)
            .values(used_at=now)
            .execution_options(synchronize_session=False)
        )
    db.commit()
    return row.email if row is not None and good else None
