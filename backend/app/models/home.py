import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Numeric, String, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


class Home(Base):
    """A place where a user keeps clothes.

    The location and timezone of the user's current home are mirrored in the columns of the same
    name on User, which weather, schedules and "today" read. HomeService keeps the two in step.
    """

    __tablename__ = "homes"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # NULL for the home every account starts with, which clients show as a translated "Home".
    name: Mapped[str | None] = mapped_column(String(100))
    timezone: Mapped[str] = mapped_column(String(50), nullable=False, default="UTC")
    location_lat: Mapped[Decimal | None] = mapped_column(Numeric(10, 8))
    location_lon: Mapped[Decimal | None] = mapped_column(Numeric(11, 8))
    location_name: Mapped[str | None] = mapped_column(String(100))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    closets: Mapped[list["Closet"]] = relationship(
        "Closet",
        back_populates="home",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="Closet.created_at",
    )


class Closet(Base):
    __tablename__ = "closets"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    home_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("homes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    home: Mapped["Home"] = relationship("Home", back_populates="closets")
