"""bug reports sent from inside the app, and their screenshots

Used only with WCDA_AUTH_MODE=accounts; the tables stay empty elsewhere.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "bug_reports",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("owner", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("details_json", sa.Text(), nullable=False),
        sa.Column("mailed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_bug_reports_owner", "bug_reports", ["owner"])
    op.create_index("ix_bug_reports_created_at", "bug_reports", ["created_at"])
    op.create_table(
        "bug_report_images",
        sa.Column(
            "report_id",
            sa.String(),
            sa.ForeignKey("bug_reports.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("position", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("image", sa.LargeBinary(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("bug_report_images")
    op.drop_table("bug_reports")
