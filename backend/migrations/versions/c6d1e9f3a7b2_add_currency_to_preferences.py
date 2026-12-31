"""add currency to user_preferences

Revision ID: c6d1e9f3a7b2
Revises: b8e4f2a6c1d3
Create Date: 2026-12-30

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c6d1e9f3a7b2"
down_revision: str | None = "b8e4f2a6c1d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("user_preferences", sa.Column("currency", sa.String(3), nullable=True))


def downgrade() -> None:
    op.drop_column("user_preferences", "currency")
