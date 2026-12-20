"""Perfil cromático das peças e arestas de compatibilidade do motor de grafo.

Tudo aqui é derivado das peças e pode ser recalculado: apagar as duas tabelas não perde dado
do usuário.
"""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Numeric, String, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ItemGraphProfile(Base):
    __tablename__ = "item_graph_profiles"

    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clothing_items.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )

    # [{"l": 17.4, "a": 5.1, "b": -21.8, "share": 0.62, "rgb": [27, 42, 74]}]
    lab_colors: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # [{"h": 221.0, "s": 47.0, "l": 20.0, "share": 0.62}]
    hsl_colors: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    # NULL quando a peça não tem nenhuma cor conhecida.
    neutral_flag: Mapped[bool | None] = mapped_column(Boolean)
    # mask, center, vocabulary ou none
    color_source: Mapped[str] = mapped_column(String(16), nullable=False)
    mask_coverage: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))

    # Resumo do que entrou no cálculo: igual ao de agora, nada a refazer.
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # updated_at da peça no momento do cálculo; peça mais nova que isto está desatualizada.
    source_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    engine_version: Mapped[str] = mapped_column(String(20), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (Index("idx_item_graph_profiles_user", "user_id"),)


class ItemGraphEdge(Base):
    __tablename__ = "item_graph_edges"

    item_a_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clothing_items.id", ondelete="CASCADE"), primary_key=True
    )
    item_b_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clothing_items.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    weight: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    # [{"code": "COLOR_NEUTRAL", "score": 0.9}]
    reason: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("item_a_id < item_b_id", name="ck_item_graph_edges_ordered"),
        Index("idx_item_graph_edges_b", "item_b_id"),
        Index("idx_item_graph_edges_user_weight", "user_id", "weight"),
    )
