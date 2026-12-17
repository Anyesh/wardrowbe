"""add a reference photo to outfits

Revision ID: b5e2f8a4c1d7
Revises: d9c4b7e2a1f6
Create Date: 2026-12-17

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b5e2f8a4c1d7"
down_revision: str | None = "d9c4b7e2a1f6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("outfits", sa.Column("photo_path", sa.String(500), nullable=True))
    op.add_column("outfits", sa.Column("photo_medium_path", sa.String(500), nullable=True))
    op.add_column("outfits", sa.Column("photo_thumbnail_path", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("outfits", "photo_thumbnail_path")
    op.drop_column("outfits", "photo_medium_path")
    op.drop_column("outfits", "photo_path")
