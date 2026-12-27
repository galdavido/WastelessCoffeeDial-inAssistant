"""How much of the AI one person may use in a day. Accounts mode only.

It keeps a loop, or a curious visitor, from running up the bill. Counted in
memory, so a restart starts the day again; the hard stop is the prepaid credit
at the AI provider. No recipe number ever depends on it.
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime
from threading import Lock
from typing import Literal

from .auth import ai_daily_cap, auth_mode

SCANS_A_DAY = 20
EXPLANATIONS_A_DAY = 60

_lock = Lock()
_used: Counter[tuple[str, str]] = Counter()
_day: date | None = None


def reset() -> None:
    with _lock:
        _used.clear()


def allow(owner: str, kind: Literal["scan", "explain"]) -> bool:
    """Whether this use fits in today's allowance. If it does, it counts."""
    global _day
    if auth_mode() != "accounts":
        return True
    most = SCANS_A_DAY if kind == "scan" else EXPLANATIONS_A_DAY
    with _lock:
        today = datetime.now(UTC).date()
        if today != _day:
            _day = today
            _used.clear()
        if _used[owner, kind] >= most or _used.total() >= ai_daily_cap():
            return False
        _used[owner, kind] += 1
        return True
