"""a shot that choked, so nothing came out

Every shot logged so far counts as one that ran: there was no way to say
otherwise.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-28
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dial_in_logs",
        sa.Column("choked", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("dial_in_logs", "choked")
