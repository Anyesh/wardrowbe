"""Builds the ZIP a user downloads as a backup of their own account.

Layout of the archive:

- data.json: one list of rows per table, with every id and image path as stored.
- photos/<image path>: every photo those rows refer to.
- manifest.json: format version, creation time, row counts and the photos that were missing on disk.

Rows are written from the mapped columns, so a column added to a model is backed up without a change
here. What is left out on purpose is listed below, and a test fails until a new table is either
backed up or excluded.
"""

import json
import logging
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from sqlalchemy import ColumnElement, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ClothingItem,
    ItemHistory,
    ItemImage,
    ItemPairScore,
    Outfit,
    OutfitItem,
    OutfitPerformance,
    Schedule,
    StyleInsight,
    User,
    UserFeedback,
    UserLearningProfile,
    UserPreference,
    WashHistory,
)
from app.services.image_service import ImageService

logger = logging.getLogger(__name__)

BACKUP_FORMAT = "wardrowbe-backup"
# Raise it only when an older reader could no longer restore the file correctly.
BACKUP_VERSION = 1

DATA_NAME = "data.json"
MANIFEST_NAME = "manifest.json"
PHOTOS_DIR = "photos"

_READ_SIZE = 1024 * 1024


def _items_of(user_id: UUID):
    return select(ClothingItem.id).where(ClothingItem.user_id == user_id)


def _outfits_of(user_id: UUID):
    return select(Outfit.id).where(Outfit.user_id == user_id)


# Parents come before the rows that refer to them, the order a restore has to insert them in.
TABLES: tuple[tuple[Any, Callable[[UUID], ColumnElement[bool]]], ...] = (
    (UserPreference, lambda uid: UserPreference.user_id == uid),
    (UserLearningProfile, lambda uid: UserLearningProfile.user_id == uid),
    (Schedule, lambda uid: Schedule.user_id == uid),
    (StyleInsight, lambda uid: StyleInsight.user_id == uid),
    (ClothingItem, lambda uid: ClothingItem.user_id == uid),
    (ItemImage, lambda uid: ItemImage.item_id.in_(_items_of(uid))),
    (WashHistory, lambda uid: WashHistory.item_id.in_(_items_of(uid))),
    (ItemPairScore, lambda uid: ItemPairScore.user_id == uid),
    (Outfit, lambda uid: Outfit.user_id == uid),
    (OutfitItem, lambda uid: OutfitItem.outfit_id.in_(_outfits_of(uid))),
    (UserFeedback, lambda uid: UserFeedback.outfit_id.in_(_outfits_of(uid))),
    (OutfitPerformance, lambda uid: OutfitPerformance.user_id == uid),
    (ItemHistory, lambda uid: ItemHistory.item_id.in_(_items_of(uid))),
)
BACKED_UP_TABLES = frozenset(model.__tablename__ for model, _ in TABLES)

EXCLUDED_TABLES = {
    "users": "written as the profile, see PROFILE_COLUMNS",
    "user_identities": "how the user signs in, which belongs to the server",
    "families": "shared with other people",
    "family_invites": "shared with other people",
    "family_outfit_ratings": "written by other people",
    "notification_settings": "holds tokens and addresses of the channels",
    "notifications": "log of what was sent",
}

PROFILE_COLUMNS = frozenset(
    {
        "display_name",
        "timezone",
        "locale",
        "location_lat",
        "location_lon",
        "location_name",
        "onboarding_completed",
        "body_measurements",
    }
)
EXCLUDED_USER_COLUMNS = frozenset(
    {
        "id",
        "family_id",
        "external_id",
        "email",
        "email_verified",
        "avatar_url",
        "role",
        "is_active",
        "last_login_at",
        "created_at",
        "updated_at",
    }
)

# The owner is whoever restores the file, and a job id means nothing outside this server's queue.
SKIPPED_COLUMNS = frozenset({"user_id", "ai_job_id"})


@dataclass(frozen=True)
class Backup:
    data: dict[str, Any]
    photos: list[str]
    created_at: datetime

    @property
    def filename(self) -> str:
        return f"wardrowbe-backup-{self.created_at:%Y-%m-%d}.zip"


def _plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    # Decimals stay text so that no digit is lost on the way through a JSON number.
    if isinstance(value, UUID | Decimal):
        return str(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, list | tuple):
        return [_plain(entry) for entry in value]
    if isinstance(value, dict):
        return {key: _plain(entry) for key, entry in value.items()}
    return value


def _url_without_secrets(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return urlunsplit((parts.scheme, parts.netloc.rpartition("@")[2], parts.path, "", ""))


def _endpoint_without_secrets(endpoint: Mapping[str, Any]) -> dict[str, Any]:
    # The key is written as null, not left out: an endpoint with no api_key entry is sent the
    # server's own key (see utils/ai_endpoints.py), which a restored URL must never receive.
    return {
        **endpoint,
        "url": _url_without_secrets(str(endpoint.get("url") or "")),
        "api_key": None,
    }


def _row(record: Any) -> dict[str, Any]:
    row = {
        column.key: _plain(getattr(record, column.key))
        for column in record.__mapper__.column_attrs
        if column.key not in SKIPPED_COLUMNS
    }
    if isinstance(record, UserPreference):
        row["ai_endpoints"] = [
            _endpoint_without_secrets(endpoint)
            for endpoint in (row["ai_endpoints"] or [])
            if isinstance(endpoint, Mapping)
        ]
    return row


def is_photo_column(name: str) -> bool:
    return name.endswith("_path")


def photo_paths(tables: Mapping[str, list[dict[str, Any]]]) -> list[str]:
    return sorted(
        {
            value
            for rows in tables.values()
            for row in rows
            for key, value in row.items()
            if is_photo_column(key) and value
        }
    )


async def collect_backup(db: AsyncSession, user: User) -> Backup:
    # One snapshot for all the tables, so that an outfit saved meanwhile cannot end up in the file
    # without its items. The level can only be set on a transaction that has not read anything yet.
    await db.commit()
    await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
    tables: dict[str, list[dict[str, Any]]] = {}
    for model, belongs_to in TABLES:
        result = await db.execute(
            select(model)
            .where(belongs_to(user.id))
            .order_by(*model.__table__.primary_key.columns)
            .execution_options(populate_existing=True)
        )
        tables[model.__tablename__] = [_row(record) for record in result.scalars()]
    await db.commit()
    profile = {name: _plain(getattr(user, name)) for name in sorted(PROFILE_COLUMNS)}
    return Backup(
        data={"profile": profile, "tables": tables},
        photos=photo_paths(tables),
        created_at=datetime.now(UTC),
    )


class _Outbox:
    """Write-only file for zipfile that hands over what was written since the last take()."""

    def __init__(self) -> None:
        self._chunks: list[bytes] = []

    def write(self, data: bytes) -> int:
        self._chunks.append(bytes(data))
        return len(data)

    def flush(self) -> None:
        pass

    def take(self) -> bytes:
        data = b"".join(self._chunks)
        self._chunks.clear()
        return data


def stored_photo(root: Path, relative: str) -> Path | None:
    path = (root / relative).resolve()
    return path if path.is_relative_to(root) and path.is_file() else None


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


def stream_backup(backup: Backup, storage_path: Path | None = None) -> Iterator[bytes]:
    """Yield the archive piece by piece, so its size is bound by neither memory nor free disk."""
    root = (storage_path or ImageService().storage_path).resolve()
    outbox = _Outbox()
    missing: list[str] = []
    with zipfile.ZipFile(outbox, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr(DATA_NAME, _json_bytes(backup.data), zipfile.ZIP_DEFLATED)
        yield outbox.take()
        for relative in backup.photos:
            path = stored_photo(root, relative)
            try:
                source = path.open("rb") if path else None
            except OSError:
                source = None
            if source is None:
                missing.append(relative)
                continue
            with source:
                entry = zipfile.ZipInfo(
                    f"{PHOTOS_DIR}/{relative}", backup.created_at.timetuple()[:6]
                )
                with archive.open(entry, "w", force_zip64=True) as target:
                    while chunk := source.read(_READ_SIZE):
                        target.write(chunk)
                        yield outbox.take()
        if missing:
            logger.warning("Backup left out %d photos missing from storage", len(missing))
        manifest = {
            "format": BACKUP_FORMAT,
            "version": BACKUP_VERSION,
            "created_at": backup.created_at.isoformat(),
            "counts": {name: len(rows) for name, rows in backup.data["tables"].items()},
            "photo_count": len(backup.photos) - len(missing),
            "missing_photos": missing,
        }
        archive.writestr(MANIFEST_NAME, _json_bytes(manifest), zipfile.ZIP_DEFLATED)
    yield outbox.take()
