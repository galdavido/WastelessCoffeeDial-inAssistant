"""where a coffee's looked-up fields came from

The nightly lookup (WCDA_BEAN_LOOKUP) fills an unknown roast level or process
from the web. looked_up keeps the page behind each such value, so it can be told
from what the bag said; looked_up_at is when the coffee was last searched for.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("beans", sa.Column("looked_up", sa.JSON(), nullable=True))
    op.add_column(
        "beans", sa.Column("looked_up_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("beans", "looked_up_at")
    op.drop_column("beans", "looked_up")
