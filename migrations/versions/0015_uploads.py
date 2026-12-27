"""whose each bag photo is

A photo used to be a file and nothing else: anyone with its name could open it,
and one scanned but never brewed could not be traced to anybody to delete.

Moves and deletes no file: it records the owner of the photos shots refer to.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "uploads",
        sa.Column("image_name", sa.String(), primary_key=True),
        # NULL: released by its owner, waiting for the file to be removed.
        sa.Column("owner", sa.String(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index("ix_uploads_owner", "uploads", ["owner"])
    op.execute(
        """
        INSERT INTO uploads (image_name, owner, created_at)
        SELECT DISTINCT ON (image_path) image_path, owner, created_at
        FROM dial_in_logs
        WHERE image_path IS NOT NULL AND image_path <> ''
        ORDER BY image_path, id
        """
    )


def downgrade() -> None:
    op.drop_table("uploads")
