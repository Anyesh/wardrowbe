"""let an outfit hold several seasons

Revision ID: e3b8a5c7d2f4
Revises: a7d3c9e1f5b2
Create Date: 2026-12-14

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e3b8a5c7d2f4"
down_revision: str | None = "a7d3c9e1f5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "outfits",
        sa.Column(
            "seasons",
            postgresql.ARRAY(sa.String(length=20)),
            nullable=False,
            server_default="{}",
        ),
    )
    # The single free-form season becomes a one-season list, spelled as the item seasons are.
    op.execute(
        """
        UPDATE outfits
        SET seasons = ARRAY[
            CASE lower(btrim(season)) WHEN 'autumn' THEN 'fall' ELSE lower(btrim(season)) END
        ]
        WHERE season IS NOT NULL AND btrim(season) <> ''
        """
    )
    op.drop_column("outfits", "season")


def downgrade() -> None:
    op.add_column("outfits", sa.Column("season", sa.String(length=20), nullable=True))
    op.execute("UPDATE outfits SET season = seasons[1] WHERE cardinality(seasons) > 0")
    op.drop_column("outfits", "seasons")
