"""add a photo of the look and one taken wearing it to outfits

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


COLUMNS = (
    "photo_path",
    "photo_medium_path",
    "photo_thumbnail_path",
    "worn_photo_path",
    "worn_photo_medium_path",
    "worn_photo_thumbnail_path",
)


def upgrade() -> None:
    for column in COLUMNS:
        op.add_column("outfits", sa.Column(column, sa.String(500), nullable=True))


def downgrade() -> None:
    for column in reversed(COLUMNS):
        op.drop_column("outfits", column)
