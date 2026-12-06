import re
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, field_validator

from app.schemas.email import EmailAddress
from app.schemas.outfit import Occasion


class NotificationChannel(StrEnum):
    ntfy = "ntfy"
    mattermost = "mattermost"
    email = "email"
    expo_push = "expo_push"
    telegram = "telegram"


class NtfyConfig(BaseModel):
    server: str = "https://ntfy.sh"
    topic: str
    token: str | None = None

    @field_validator("server")
    @classmethod
    def validate_server(cls, v: str) -> str:
        if not v.startswith("http://") and not v.startswith("https://"):
            raise ValueError("Server URL must start with http:// or https://")
        if len(v) > 500:
            raise ValueError("Server URL must be 500 characters or fewer")
        return v.rstrip("/")

    @field_validator("topic")
    @classmethod
    def validate_topic(cls, v: str) -> str:
        if not v or len(v) < 3:
            raise ValueError("Topic must be at least 3 characters")
        if not v.replace("-", "").replace("_", "").isalnum():
            raise ValueError("Topic can only contain letters, numbers, - and _")
        return v


class MattermostConfig(BaseModel):
    webhook_url: str

    @field_validator("webhook_url")
    @classmethod
    def validate_webhook(cls, v: str) -> str:
        if not v.startswith("https://"):
            raise ValueError("Webhook URL must use HTTPS")
        if "/hooks/" not in v:
            raise ValueError("Invalid Mattermost webhook URL format")
        return v


# The token is part of the Bot API URL path, so anything outside BotFather's format is refused
# rather than letting a "/" or "?" change which endpoint is called.
_TELEGRAM_BOT_TOKEN = re.compile(r"\d+:[A-Za-z0-9_-]{30,}")
# A numeric chat id (negative for groups and channels) or a public channel's @username.
_TELEGRAM_CHAT_ID = re.compile(r"-?\d+|@[A-Za-z][A-Za-z0-9_]{4,31}")


class TelegramConfig(BaseModel):
    bot_token: str
    chat_id: str

    @field_validator("bot_token")
    @classmethod
    def validate_bot_token(cls, v: str) -> str:
        v = v.strip()
        if not _TELEGRAM_BOT_TOKEN.fullmatch(v):
            raise ValueError("Bot token must look like 123456789:ABC... as BotFather gives it")
        return v

    @field_validator("chat_id", mode="before")
    @classmethod
    def validate_chat_id(cls, v: object) -> str:
        v = str(v).strip()
        if not _TELEGRAM_CHAT_ID.fullmatch(v):
            raise ValueError("Chat ID must be a number such as 123456789 or a @channelname")
        return v


class EmailConfig(BaseModel):
    address: EmailAddress


class ExpoPushConfig(BaseModel):
    push_token: str

    @field_validator("push_token")
    @classmethod
    def validate_token(cls, v: str) -> str:
        if not v.startswith("ExponentPushToken[") and not v.startswith("ExpoPushToken["):
            raise ValueError("Invalid Expo push token format")
        return v


# Notification settings schemas
class NotificationSettingsBase(BaseModel):
    channel: NotificationChannel
    enabled: bool = True
    priority: int = 1
    config: dict


class NotificationSettingsCreate(NotificationSettingsBase):
    pass


class NotificationSettingsUpdate(BaseModel):
    enabled: bool | None = None
    priority: int | None = None
    config: dict | None = None


class NotificationSettingsResponse(NotificationSettingsBase):
    id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime
    config_error: str | None = None

    # A stored config that is not an object is reported through config_error, and showing it as
    # empty keeps the rest of the user's channels listable so the broken one can be deleted.
    @field_validator("config", mode="before")
    @classmethod
    def config_as_object(cls, value: object) -> dict:
        return value if isinstance(value, dict) else {}

    class Config:
        from_attributes = True


# Schedule schemas
class ScheduleBase(BaseModel):
    day_of_week: int  # 0=Monday, 6=Sunday (day to WEAR the outfit)
    notification_time: str  # HH:MM format
    occasion: Occasion = "casual"
    enabled: bool = True
    notify_day_before: bool = False  # If True, notification comes evening before

    @field_validator("day_of_week")
    @classmethod
    def validate_day(cls, v: int) -> int:
        if v < 0 or v > 6:
            raise ValueError("day_of_week must be 0-6 (Monday-Sunday)")
        return v

    @field_validator("notification_time")
    @classmethod
    def validate_time(cls, v: str) -> str:
        if not re.match(r"^([01]?[0-9]|2[0-3]):[0-5][0-9]$", v):
            raise ValueError("notification_time must be in HH:MM format")
        return v


class ScheduleCreate(ScheduleBase):
    pass


class ScheduleUpdate(BaseModel):
    day_of_week: int | None = None
    notification_time: str | None = None
    occasion: Occasion | None = None
    enabled: bool | None = None
    notify_day_before: bool | None = None

    @field_validator("notification_time")
    @classmethod
    def validate_time(cls, v: str | None) -> str | None:
        if v is not None and not re.match(r"^([01]?[0-9]|2[0-3]):[0-5][0-9]$", v):
            raise ValueError("notification_time must be in HH:MM format")
        return v

    @field_validator("day_of_week")
    @classmethod
    def validate_day(cls, v: int | None) -> int | None:
        if v is not None and (v < 0 or v > 6):
            raise ValueError("day_of_week must be 0-6 (Monday-Sunday)")
        return v


class ScheduleResponse(BaseModel):
    id: UUID
    user_id: UUID
    day_of_week: int
    notification_time: str  # Converted from Time object
    occasion: str
    enabled: bool
    notify_day_before: bool
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True

    @field_validator("notification_time", mode="before")
    @classmethod
    def convert_time(cls, v):
        if hasattr(v, "strftime"):
            return v.strftime("%H:%M")
        return v


# Notification delivery tracking
class NotificationResponse(BaseModel):
    id: UUID
    user_id: UUID
    outfit_id: UUID | None
    channel: str
    status: str
    attempts: int
    sent_at: datetime | None
    delivered_at: datetime | None
    error_message: str | None
    created_at: datetime

    class Config:
        from_attributes = True


class TestNotificationRequest(BaseModel):
    pass


class TestNotificationResponse(BaseModel):
    success: bool
    message: str


class MessageResponse(BaseModel):
    message: str
