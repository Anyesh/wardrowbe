"""homes and closets, one home for every existing user

Revision ID: f1a7c3e9b2d5
Revises: c6d1e9f3a7b2
Create Date: 2026-12-31

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "f1a7c3e9b2d5"
down_revision: str | None = "c6d1e9f3a7b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _id_column() -> sa.Column:
    return sa.Column(
        "id", UUID(as_uuid=True), primary_key=True, server_default=sa.text("gen_random_uuid()")
    )


def _timestamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    # Taken first so that a running backend cannot add a user between the backfill and the commit.
    op.execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE")
    op.create_table(
        "homes",
        _id_column(),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=True),
        sa.Column("timezone", sa.String(50), nullable=False, server_default="UTC"),
        sa.Column("location_lat", sa.Numeric(10, 8), nullable=True),
        sa.Column("location_lon", sa.Numeric(11, 8), nullable=True),
        sa.Column("location_name", sa.String(100), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
    )
    op.create_index("ix_homes_user_id", "homes", ["user_id"])
    op.create_table(
        "closets",
        _id_column(),
        sa.Column(
            "home_id",
            UUID(as_uuid=True),
            sa.ForeignKey("homes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(100), nullable=False),
        _timestamp("created_at"),
    )
    op.create_index("ix_closets_home_id", "closets", ["home_id"])

    op.add_column("users", sa.Column("current_home_id", UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_users_current_home_id",
        "users",
        "homes",
        ["current_home_id"],
        ["id"],
        ondelete="SET NULL",
    )
    for column, table in (("home_id", "homes"), ("closet_id", "closets")):
        op.add_column("clothing_items", sa.Column(column, UUID(as_uuid=True), nullable=True))
        op.create_foreign_key(
            f"fk_clothing_items_{column}",
            "clothing_items",
            table,
            [column],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_index(f"ix_clothing_items_{column}", "clothing_items", [column])

    op.execute(
        """
        INSERT INTO homes (user_id, timezone, location_lat, location_lon, location_name)
        SELECT id, COALESCE(timezone, 'UTC'), location_lat, location_lon, location_name FROM users
        """
    )
    # The triggers would stamp every user and item as edited just now.
    for table in ("users", "clothing_items"):
        op.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
    op.execute(
        "UPDATE users SET current_home_id = homes.id FROM homes WHERE homes.user_id = users.id"
    )
    op.execute(
        """
        UPDATE clothing_items SET home_id = homes.id
        FROM homes WHERE homes.user_id = clothing_items.user_id
        """
    )
    for table in ("users", "clothing_items"):
        op.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")


def downgrade() -> None:
    # The current home's location is already in the users columns; the other homes are lost.
    for column in ("closet_id", "home_id"):
        op.drop_index(f"ix_clothing_items_{column}", table_name="clothing_items")
        op.drop_constraint(f"fk_clothing_items_{column}", "clothing_items", type_="foreignkey")
        op.drop_column("clothing_items", column)
    op.drop_constraint("fk_users_current_home_id", "users", type_="foreignkey")
    op.drop_column("users", "current_home_id")
    op.drop_table("closets")
    op.drop_table("homes")
