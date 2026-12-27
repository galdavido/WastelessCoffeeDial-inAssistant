"""record whether a recommendation came from the engine or the AI card

The experimental AI suggestion (WCDA_AI_SUGGESTION) stores its proposals in the
same table, so a shot can be linked to whichever one was followed and the two
compared later. Every existing row is the engine's.

The downgrade refuses while AI rows exist: without the column they would pass
for engine recommendations and corrupt the back-test.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "ck_recommendations_source"
_TABLE = "recommendations"


def upgrade() -> None:
    op.add_column(
        _TABLE,
        sa.Column("source", sa.String(), nullable=False, server_default="engine"),
    )
    op.create_check_constraint(_NAME, _TABLE, "source IN ('engine', 'ai')")


def downgrade() -> None:
    count = (
        op.get_bind()
        .execute(sa.text("SELECT count(*) FROM recommendations WHERE source = 'ai'"))
        .scalar_one()
    )
    if count:
        raise RuntimeError(
            f"{count} recommendations came from the AI card; "
            "without the source column they would pass for the engine's"
        )
    op.drop_constraint(_NAME, _TABLE, type_="check")
    op.drop_column(_TABLE, "source")
