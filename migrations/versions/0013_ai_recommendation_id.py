"""link a shot to the AI's proposal as well as the engine's

Until now a shot pointed at one recommendation, whichever the user said they
followed. Both are now kept beside what was actually set, so nobody has to say
which one they brewed. A shot already linked to an AI row moves to the new
column.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLE = "dial_in_logs"
_COLUMN = "ai_recommendation_id"
_NAME = "dial_in_logs_ai_recommendation_id_fkey"


def upgrade() -> None:
    op.add_column(_TABLE, sa.Column(_COLUMN, sa.Integer(), nullable=True))
    op.create_foreign_key(_NAME, _TABLE, "recommendations", [_COLUMN], ["id"])
    op.execute(
        "UPDATE dial_in_logs l SET ai_recommendation_id = l.recommendation_id, "
        "recommendation_id = NULL FROM recommendations r "
        "WHERE r.id = l.recommendation_id AND r.source = 'ai'"
    )


def downgrade() -> None:
    # Only where no engine link would be overwritten; the rest of the AI links
    # are lost, their recommendation rows are not.
    op.execute(
        "UPDATE dial_in_logs SET recommendation_id = ai_recommendation_id "
        "WHERE recommendation_id IS NULL"
    )
    op.drop_constraint(_NAME, _TABLE, type_="foreignkey")
    op.drop_column(_TABLE, _COLUMN)
