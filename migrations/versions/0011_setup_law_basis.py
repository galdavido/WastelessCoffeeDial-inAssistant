"""allow 'setup_law' as a recommendation's basis

The engine has returned basis 'setup_law' since 2026-09-13 (59918e7): a coffee
with no shots of its own, on a setup whose grind law is fitted, gets its first
setting solved from that law. ck_recommendations_basis (0002) never learnt the
value, so storing such a recipe failed the check and the request was a 500
("could not refresh recommendation"). It stayed hidden until a setup gained a
fitted law with a coffee still unbrewed on it.

The downgrade refuses while any 'setup_law' row exists, rather than deleting
recommendations to fit the older check.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-16
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NAME = "ck_recommendations_basis"
_TABLE = "recommendations"


def upgrade() -> None:
    op.drop_constraint(_NAME, _TABLE, type_="check")
    op.create_check_constraint(
        _NAME,
        _TABLE,
        "basis IS NULL OR basis IN ('prior', 'history', 'calibrated', 'setup_law')",
    )


def downgrade() -> None:
    count = (
        op.get_bind()
        .execute(
            sa.text("SELECT count(*) FROM recommendations WHERE basis = 'setup_law'")
        )
        .scalar_one()
    )
    if count:
        raise RuntimeError(
            f"{count} recommendations have basis 'setup_law'; "
            "the 0010 check cannot hold them"
        )
    op.drop_constraint(_NAME, _TABLE, type_="check")
    op.create_check_constraint(
        _NAME,
        _TABLE,
        "basis IS NULL OR basis IN ('prior', 'history', 'calibrated')",
    )
