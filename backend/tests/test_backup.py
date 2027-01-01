import io
import json
import zipfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database import Base
from app.models import (
    ClothingItem,
    ItemHistory,
    ItemImage,
    NotificationSettings,
    Outfit,
    OutfitItem,
    User,
    UserFeedback,
    UserPreference,
    WashHistory,
)
from app.models.item import ItemStatus
from app.models.outfit import OutfitSource, OutfitStatus
from app.services import backup_service
from app.services.backup_service import (
    BACKED_UP_TABLES,
    EXCLUDED_TABLES,
    EXCLUDED_USER_COLUMNS,
    PROFILE_COLUMNS,
    Backup,
    stream_backup,
)

URL = "/api/v1/users/me/backup"


def _store(relative: str, content: bytes) -> str:
    path = Path(get_settings().storage_path) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return relative


def _item(user: User, **fields) -> ClothingItem:
    fields.setdefault("image_path", f"{user.id}/{uuid4().hex}.jpg")
    return ClothingItem(user_id=user.id, type="shirt", status=ItemStatus.ready, **fields)


def _outfit(user: User, **fields) -> Outfit:
    return Outfit(
        user_id=user.id,
        occasion="casual",
        status=OutfitStatus.accepted,
        source=OutfitSource.manual,
        **fields,
    )


async def _other_user(db: AsyncSession) -> User:
    uid = uuid4()
    user = User(id=uid, email=f"backup-{uid}@example.com", display_name="Someone Else")
    db.add(user)
    await db.commit()
    return user


async def _download(client: AsyncClient, headers) -> zipfile.ZipFile:
    response = await client.get(URL, headers=headers)
    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.testzip() is None
    return archive


def _json(archive: zipfile.ZipFile, name: str):
    return json.loads(archive.read(name))


def test_every_table_is_backed_up_or_excluded_on_purpose():
    assert not BACKED_UP_TABLES & EXCLUDED_TABLES.keys()
    assert set(Base.metadata.tables) == BACKED_UP_TABLES | EXCLUDED_TABLES.keys()


def test_every_user_column_is_in_the_profile_or_excluded_on_purpose():
    assert not PROFILE_COLUMNS & EXCLUDED_USER_COLUMNS
    assert {c.key for c in User.__table__.columns} == PROFILE_COLUMNS | EXCLUDED_USER_COLUMNS


@pytest.mark.asyncio
async def test_requires_sign_in(client: AsyncClient):
    assert (await client.get(URL)).status_code == 401


@pytest.mark.asyncio
async def test_empty_account(client: AsyncClient, test_user: User, auth_headers):
    response = await client.get(URL, headers=auth_headers)
    assert response.headers["content-type"] == "application/zip"
    assert "wardrowbe-backup-" in response.headers["content-disposition"]
    assert response.headers["content-encoding"] == "identity"

    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert archive.namelist() == ["data.json", "manifest.json"]
    manifest = _json(archive, "manifest.json")
    assert (manifest["format"], manifest["version"]) == ("wardrowbe-backup", 1)
    assert set(manifest["counts"]) == BACKED_UP_TABLES
    assert _json(archive, "data.json")["profile"]["display_name"] == test_user.display_name


@pytest.mark.asyncio
async def test_holds_rows_and_photos(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    photos = {
        name: _store(f"{test_user.id}/{uuid4().hex}.jpg", name.encode())
        for name in ("main", "thumb", "original", "extra", "look", "worn")
    }
    item = _item(
        test_user,
        name="Camicia di lino",
        image_path=photos["main"],
        thumbnail_path=photos["thumb"],
        original_image_path=photos["original"],
        purchase_price=Decimal("49.90"),
        ai_job_id="job",
        is_archived=True,
    )
    db_session.add(item)
    await db_session.flush()
    outfit = _outfit(test_user, photo_path=photos["look"], worn_photo_path=photos["worn"])
    db_session.add(outfit)
    await db_session.flush()
    db_session.add_all(
        [
            ItemImage(item_id=item.id, image_path=photos["extra"]),
            ItemHistory(item_id=item.id, outfit_id=outfit.id, worn_at=date(2026, 12, 1)),
            WashHistory(item_id=item.id, washed_at=date(2026, 12, 2)),
            OutfitItem(outfit_id=outfit.id, item_id=item.id, position=0, board_cx=0.25),
            UserFeedback(outfit_id=outfit.id, rating=5),
        ]
    )
    await db_session.commit()

    archive = await _download(client, auth_headers)

    tables = _json(archive, "data.json")["tables"]
    (row,) = tables["clothing_items"]
    assert row["id"] == str(item.id)
    assert row["name"] == "Camicia di lino"
    assert row["purchase_price"] == "49.90"
    assert row["status"] == "ready"
    assert row["is_archived"] is True
    assert not {"user_id", "ai_job_id"} & row.keys()
    assert tables["outfit_items"][0]["board_cx"] == 0.25
    assert tables["item_history"][0]["worn_at"] == "2026-12-01"
    assert tables["user_feedback"][0]["rating"] == 5
    assert len(tables["wash_history"]) == len(tables["item_images"]) == 1

    for name, path in photos.items():
        assert archive.read(f"photos/{path}") == name.encode()
    manifest = _json(archive, "manifest.json")
    assert manifest["photo_count"] == len(photos)
    assert manifest["missing_photos"] == []


@pytest.mark.asyncio
async def test_leaves_out_other_accounts(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    other = await _other_user(db_session)
    item, outfit = _item(other, name="Not mine"), _outfit(other)
    db_session.add_all([item, outfit])
    await db_session.flush()
    db_session.add_all(
        [
            ItemImage(item_id=item.id, image_path=item.image_path),
            ItemHistory(item_id=item.id, worn_at=date(2026, 12, 1)),
            WashHistory(item_id=item.id, washed_at=date(2026, 12, 1)),
            OutfitItem(outfit_id=outfit.id, item_id=item.id, position=0),
            UserFeedback(outfit_id=outfit.id, rating=1),
            UserPreference(user_id=other.id),
        ]
    )
    await db_session.commit()

    archive = await _download(client, auth_headers)

    assert not any(_json(archive, "manifest.json")["counts"].values())


@pytest.mark.asyncio
async def test_holds_no_secrets(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    db_session.add_all(
        [
            UserPreference(
                user_id=test_user.id,
                ai_endpoints=[
                    {
                        "id": "a",
                        "name": "Mine",
                        "url": "https://me:hunter2@ai.example.com:8443/v1?key=hunter2",
                        "api_key": "hunter2",
                    },
                    {"name": "Uses the server key", "url": "http://ollama:11434/v1"},
                ],
            ),
            NotificationSettings(user_id=test_user.id, channel="ntfy", config={"token": "hunter2"}),
        ]
    )
    await db_session.commit()

    archive = await _download(client, auth_headers)

    data = archive.read("data.json").decode()
    assert "hunter2" not in data
    assert test_user.email not in data
    (preferences,) = json.loads(data)["tables"]["user_preferences"]
    first, second = preferences["ai_endpoints"]
    assert first["url"] == "https://ai.example.com:8443/v1"
    # Present and null: without the entry, the restored endpoint would be sent the server's key.
    assert first["api_key"] is None
    assert second["api_key"] is None and "api_key" in second


@pytest.mark.asyncio
async def test_reports_missing_photos_and_stays_inside_the_storage(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    outside = Path(get_settings().storage_path).parent / f"outside-{uuid4().hex}.jpg"
    outside.write_bytes(b"private")
    gone, escape = f"{test_user.id}/gone.jpg", f"../{outside.name}"
    db_session.add_all([_item(test_user, image_path=gone), _item(test_user, image_path=escape)])
    await db_session.commit()
    try:
        archive = await _download(client, auth_headers)
    finally:
        outside.unlink()

    assert not [name for name in archive.namelist() if name.startswith("photos/")]
    assert _json(archive, "manifest.json")["missing_photos"] == sorted([gone, escape])


def _backup_of(*photos: str) -> Backup:
    return Backup({"profile": {}, "tables": {}}, list(photos), datetime.now(UTC))


def test_streams_one_photo_at_a_time():
    content = bytes(range(256)) * 4096
    folder = uuid4()
    photos = [_store(f"{folder}/{name}.jpg", content) for name in "abc"]

    pieces = list(stream_backup(_backup_of(*photos)))

    assert max(map(len, pieces)) < len(content) * 1.5
    archive = zipfile.ZipFile(io.BytesIO(b"".join(pieces)))
    assert [archive.read(f"photos/{photo}") for photo in photos] == [content] * 3


def test_failing_storage_breaks_the_download_off(monkeypatch: pytest.MonkeyPatch):
    store = Mock(read=Mock(side_effect=OSError("storage is down")))
    monkeypatch.setattr(backup_service, "get_object_store", lambda: store)
    with pytest.raises(OSError, match="storage is down"):
        list(stream_backup(_backup_of("a.jpg")))
