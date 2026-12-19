"""add the Studio board layout to outfit items

Revision ID: d9c4b7e2a1f6
Revises: e3b8a5c7d2f4
Create Date: 2026-12-07

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d9c4b7e2a1f6"
down_revision: str | None = "e3b8a5c7d2f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("outfit_items", sa.Column("board_cx", sa.Float(), nullable=True))
    op.add_column("outfit_items", sa.Column("board_cy", sa.Float(), nullable=True))
    op.add_column("outfit_items", sa.Column("board_w", sa.Float(), nullable=True))
    op.add_column("outfit_items", sa.Column("board_z", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("outfit_items", "board_z")
    op.drop_column("outfit_items", "board_w")
    op.drop_column("outfit_items", "board_cy")
    op.drop_column("outfit_items", "board_cx")
