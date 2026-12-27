"""accounts, the codes that sign people in, and their sessions

Used only with WCDA_AUTH_MODE=accounts; the tables stay empty elsewhere.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _time(name: str, *, nullable: bool = False) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("email", sa.String(), nullable=False),
        _time("created_at"),
        sa.UniqueConstraint("email", name="uq_accounts_email"),
    )
    op.create_table(
        "auth_challenges",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("email", sa.String(), nullable=False),
        sa.Column("code_hash", sa.String(), nullable=False),
        sa.Column("ip_hash", sa.String(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        _time("created_at"),
        _time("expires_at"),
        _time("used_at", nullable=True),
        sa.CheckConstraint(
            "purpose IN ('sign_in', 'delete')", name="ck_auth_challenges_purpose"
        ),
    )
    op.create_index(
        "ix_auth_challenges_email_created_at",
        "auth_challenges",
        ["email", "created_at"],
    )
    op.create_index(
        "ix_auth_challenges_ip_hash_created_at",
        "auth_challenges",
        ["ip_hash", "created_at"],
    )
    op.create_table(
        "auth_sessions",
        sa.Column("token_hash", sa.String(), primary_key=True),
        sa.Column(
            "account_id", sa.String(), sa.ForeignKey("accounts.id"), nullable=False
        ),
        _time("created_at"),
        _time("last_seen_at"),
        _time("expires_at"),
    )
    op.create_index("ix_auth_sessions_account_id", "auth_sessions", ["account_id"])


def downgrade() -> None:
    op.drop_table("auth_sessions")
    op.drop_table("auth_challenges")
    op.drop_table("accounts")
