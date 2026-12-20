"""add wardrobe graph tables

Perfil cromático por peça e arestas de compatibilidade do motor de grafo. As duas tabelas são
derivadas e se refazem a qualquer momento; nenhuma tabela existente é alterada.

Revision ID: f7a1c3d5e9b2
Revises: e3b8a5c7d2f4
Create Date: 2026-12-20

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "f7a1c3d5e9b2"
down_revision: str | None = "e3b8a5c7d2f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "item_graph_profiles",
        sa.Column(
            "item_id",
            UUID(as_uuid=True),
            sa.ForeignKey("clothing_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("lab_colors", JSONB, nullable=False, server_default="[]"),
        sa.Column("hsl_colors", JSONB, nullable=False, server_default="[]"),
        sa.Column("neutral_flag", sa.Boolean, nullable=True),
        sa.Column("color_source", sa.String(16), nullable=False),
        sa.Column("mask_coverage", sa.Numeric(5, 4), nullable=True),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("source_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("engine_version", sa.String(20), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("idx_item_graph_profiles_user", "item_graph_profiles", ["user_id"])

    op.create_table(
        "item_graph_edges",
        sa.Column(
            "item_a_id",
            UUID(as_uuid=True),
            sa.ForeignKey("clothing_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "item_b_id",
            UUID(as_uuid=True),
            sa.ForeignKey("clothing_items.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("weight", sa.Numeric(5, 4), nullable=False),
        sa.Column("reason", JSONB, nullable=False, server_default="[]"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("item_a_id < item_b_id", name="ck_item_graph_edges_ordered"),
    )
    op.create_index("idx_item_graph_edges_b", "item_graph_edges", ["item_b_id"])
    op.create_index("idx_item_graph_edges_user_weight", "item_graph_edges", ["user_id", "weight"])


def downgrade() -> None:
    op.drop_table("item_graph_edges")
    op.drop_table("item_graph_profiles")
