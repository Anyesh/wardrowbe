import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Optional

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.outfit import Outfit
    from app.models.user import User


# Columns that mirror the tags JSONB key of the same name, so every writer of one must write both.
TAG_COLUMNS = ("colors", "primary_color", "pattern", "material", "style", "season", "formality")


class ItemStatus(enum.StrEnum):
    processing = "processing"
    ready = "ready"
    error = "error"
    archived = "archived"


class TaggingStatus(enum.StrEnum):
    pending = "pending"
    tagged = "tagged"


class ProcessingKind(enum.StrEnum):
    rotate = "rotate"
    background_removal = "background_removal"


class TaggedBy(enum.StrEnum):
    auto = "auto"
    manual = "manual"


class ClothingItem(Base):
    __tablename__ = "clothing_items"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )

    # Where the item is kept. NULL (no home, or only no closet) means it is not sorted yet, and
    # an item without a home is suggested everywhere.
    home_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("homes.id", ondelete="SET NULL"), index=True
    )
    closet_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("closets.id", ondelete="SET NULL"), index=True
    )

    # Image paths
    image_path: Mapped[str] = mapped_column(String(500), nullable=False)
    thumbnail_path: Mapped[str | None] = mapped_column(String(500))
    medium_path: Mapped[str | None] = mapped_column(String(500))
    original_image_path: Mapped[str | None] = mapped_column(String(500))
    image_hash: Mapped[str | None] = mapped_column(String(16), index=True)  # pHash hex string
    # Client-generated idempotency key for the durable bulk-upload queue (frontend
    # IndexedDB record id). Unique per user when set, enforced by a partial index
    # (migration b1c2d3e4f5a6) so a retried/duplicated upload of the same queued
    # record cannot create a second item. NULL for uploads outside that flow.
    upload_key: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Classification
    type: Mapped[str] = mapped_column(String(50), nullable=False)
    subtype: Mapped[str | None] = mapped_column(String(50))

    # Tags and attributes
    tags: Mapped[dict] = mapped_column(JSONB, default=dict)
    colors: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    primary_color: Mapped[str | None] = mapped_column(String(50))
    pattern: Mapped[str | None] = mapped_column(String(50))
    material: Mapped[str | None] = mapped_column(String(50))
    style: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    formality: Mapped[str | None] = mapped_column(String(50))
    season: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)

    # AI metadata
    status: Mapped[ItemStatus] = mapped_column(
        Enum(ItemStatus, name="item_status"), default=ItemStatus.processing
    )
    ai_job_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Set only for non-tagging jobs that reuse status=processing (currently just
    # background removal), so get_tagging_progress can exclude them from the
    # site-wide AI-tagging banner. NULL for every tagging-flow row.
    processing_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # Set only by tagging.py's attempt loop (from NULL), and reset to NULL only by
    # the status=processing writers in item_service.py/items.py. A future writer of
    # status=processing must reset this too, or the stale-item sweep in worker.py
    # can misjudge a fresh attempt as an old, lost one.
    ai_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set only when an actual AI tagging attempt fails (not on queue-infrastructure
    # failures), and drives the retry cooldown in ItemService.claim_error_item_for_retry.
    ai_failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Written when a tagging attempt succeeds, and cleared whenever a new attempt
    # starts, so it always pairs with the ai_started_at of the same attempt. A
    # re-analysis that kept the old value would report a duration spanning both
    # runs, or a negative one.
    ai_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ai_processed: Mapped[bool] = mapped_column(Boolean, default=False)
    ai_confidence: Mapped[Decimal | None] = mapped_column(Numeric(3, 2))
    ai_raw_response: Mapped[dict | None] = mapped_column(JSONB)

    # Tagging lifecycle (external agent hand-off)
    tagging_status: Mapped[TaggingStatus] = mapped_column(
        Enum(TaggingStatus, name="tagging_status"), nullable=False, default=TaggingStatus.pending
    )
    tagged_by: Mapped[TaggedBy | None] = mapped_column(Enum(TaggedBy, name="tagged_by"))
    tagged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Usage tracking
    wear_count: Mapped[int] = mapped_column(Integer, default=0)
    last_worn_at: Mapped[date | None] = mapped_column(Date)
    last_suggested_at: Mapped[date | None] = mapped_column(Date)
    suggestion_count: Mapped[int] = mapped_column(Integer, default=0)
    acceptance_count: Mapped[int] = mapped_column(Integer, default=0)

    # Wash tracking
    wears_since_wash: Mapped[int] = mapped_column(Integer, default=0)
    last_washed_at: Mapped[date | None] = mapped_column(Date)
    wash_interval: Mapped[int | None] = mapped_column(Integer)
    needs_wash: Mapped[bool] = mapped_column(Boolean, default=False)

    # AI description (human-readable caption)
    ai_description: Mapped[str | None] = mapped_column(Text)

    # User metadata
    name: Mapped[str | None] = mapped_column(String(100))
    brand: Mapped[str | None] = mapped_column(String(100))
    purchase_date: Mapped[date | None] = mapped_column(Date)
    purchase_price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    # Bought secondhand, thrifted or vintage rather than new. Server default only: with a
    # Python one every ORM insert would name the column, including the migration tests that
    # insert rows into a schema from before it existed.
    secondhand: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=false())
    notes: Mapped[str | None] = mapped_column(Text)
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)

    # Lifecycle
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    archive_reason: Mapped[str | None] = mapped_column(String(50))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    user: Mapped["User"] = relationship("User", back_populates="clothing_items")
    wear_history: Mapped[list["ItemHistory"]] = relationship(
        "ItemHistory", back_populates="item", cascade="all, delete-orphan"
    )
    wash_history: Mapped[list["WashHistory"]] = relationship(
        "WashHistory", back_populates="item", cascade="all, delete-orphan"
    )
    additional_images: Mapped[list["ItemImage"]] = relationship(
        "ItemImage",
        back_populates="item",
        cascade="all, delete-orphan",
        order_by="ItemImage.position",
    )


class ItemHistory(Base):
    __tablename__ = "item_history"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clothing_items.id", ondelete="CASCADE"), nullable=False
    )
    outfit_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("outfits.id", ondelete="SET NULL")
    )

    worn_at: Mapped[date] = mapped_column(Date, nullable=False)
    occasion: Mapped[str | None] = mapped_column(String(50))
    notes: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    item: Mapped["ClothingItem"] = relationship("ClothingItem", back_populates="wear_history")
    outfit: Mapped[Optional["Outfit"]] = relationship("Outfit")


class WashHistory(Base):
    __tablename__ = "wash_history"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clothing_items.id", ondelete="CASCADE"), nullable=False
    )

    washed_at: Mapped[date] = mapped_column(Date, nullable=False)
    method: Mapped[str | None] = mapped_column(String(50))
    notes: Mapped[str | None] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    item: Mapped["ClothingItem"] = relationship("ClothingItem", back_populates="wash_history")


class ItemImage(Base):
    __tablename__ = "item_images"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("clothing_items.id", ondelete="CASCADE"), nullable=False
    )

    image_path: Mapped[str] = mapped_column(String(500), nullable=False)
    thumbnail_path: Mapped[str | None] = mapped_column(String(500))
    medium_path: Mapped[str | None] = mapped_column(String(500))
    position: Mapped[int] = mapped_column(Integer, default=0)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # Relationships
    item: Mapped["ClothingItem"] = relationship("ClothingItem", back_populates="additional_images")
