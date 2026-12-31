from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.models.outfit import TimeOfDay


class CalendarConnectRequest(BaseModel):
    # SecretStr, so that the address does not show up in a repr or a traceback.
    url: Annotated[SecretStr, Field(min_length=1, max_length=2000)]


class CalendarEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    starts_at: datetime
    ends_at: datetime
    all_day: bool
    # What the title suggests, or null when it says nothing about how to dress.
    occasion: str | None
    time_of_day: TimeOfDay


class CalendarResponse(BaseModel):
    """The address itself is never sent back."""

    status: Literal["not_connected", "connected", "unavailable"]
    events: list[CalendarEventResponse] = Field(default_factory=list)
