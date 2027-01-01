from datetime import datetime
from decimal import Decimal
from typing import Annotated, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.text import SingleLineName
from app.schemas.user import Latitude, Longitude, PlaceName

HomeName = Annotated[SingleLineName, Field(min_length=1, max_length=100)]


class _HomeLocation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location_lat: Latitude | None = None
    location_lon: Longitude | None = None
    location_name: PlaceName | None = None

    @model_validator(mode="after")
    def _coordinates_come_in_pairs(self) -> Self:
        if (self.location_lat is None) != (self.location_lon is None):
            raise ValueError("location_lat and location_lon must be sent together")
        return self


class HomeCreate(_HomeLocation):
    name: HomeName
    # Defaults to the user's current timezone.
    timezone: str | None = Field(None, max_length=50)


class HomeUpdate(_HomeLocation):
    name: HomeName | None = None
    timezone: str | None = Field(None, max_length=50)


class ClosetWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: HomeName


class ClosetResponse(BaseModel):
    id: UUID
    name: str
    item_count: int = 0


class HomeResponse(BaseModel):
    id: UUID
    name: str | None = None
    timezone: str
    location_lat: Decimal | None = None
    location_lon: Decimal | None = None
    location_name: str | None = None
    is_current: bool
    item_count: int = 0
    closets: list[ClosetResponse] = Field(default_factory=list)
    created_at: datetime
