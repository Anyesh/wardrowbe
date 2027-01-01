import io
import json
import zipfile
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import create_access_token
from app.config import get_settings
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
from app.models.item import ItemStatus
from app.models.outfit import OutfitSource, OutfitStatus
from app.services import backup_service, restore_service
from app.services.backup_service import BACKED_UP_TABLES
from app.services.restore_merge import _pair_up
from app.services.restore_service import CHUNK_SIZE, RestoreUpload
from tests.identity_helpers import add_users_with_identities

URL = "/api/v1/users/me/backup"


@pytest.fixture(autouse=True)
def cleared_suggestions(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    # The Redis pool outlives a test's event loop, so the real call would fail and log an error.
    clear = AsyncMock()
    monkeypatch.setattr(restore_service, "clear_suggestions", clear)
    return clear


def _storage() -> Path:
    return Path(get_settings().storage_path)


def _photo(user: User, color: str, format: str = "JPEG") -> str:
    relative = f"{user.id}/{uuid4().hex}.jpg"
    path = _storage() / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (20, 30), color).save(path, format=format)
    return relative


def _files(user: User) -> set[str]:
    folder = _storage() / str(user.id)
    return {path.name for path in folder.iterdir()} if folder.exists() else set()


async def _fill(db: AsyncSession, user: User) -> dict[str, UUID]:
    """An account with a row in every table that is backed up."""
    first, second = (
        ClothingItem(
            user_id=user.id,
            type="shirt",
            name=name,
            status=ItemStatus.ready,
            image_path=_photo(user, color),
            tags={"fit": "slim", "nested": [1, None, "x"]},
            colors=["navy"],
            purchase_price=Decimal("49.90"),
            purchase_date=date(2026, 1, 2),
            ai_confidence=Decimal("0.85"),
            created_at=datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC),
        )
        for name, color in (("Camicia", "blue"), ("Giacca", "red"))
    )
    first.original_image_path = _photo(user, "green")
    db.add_all([first, second])
    await db.flush()
    low, high = sorted((first.id, second.id))
    outfit, copy = (
        Outfit(
            user_id=user.id,
            occasion="casual",
            status=OutfitStatus.accepted,
            source=OutfitSource.manual,
            source_item_id=first.id,
            seasons=["summer"],
            updated_at=datetime(2026, 5, 5, tzinfo=UTC),
        )
        for _ in range(2)
    )
    outfit.worn_photo_path = _photo(user, "yellow")
    db.add_all([outfit, copy])
    await db.flush()
    # The backup lists rows by id, so an outfit cloned from a later one checks the insert order.
    earlier, later = sorted((outfit, copy), key=lambda row: row.id)
    earlier.cloned_from_outfit_id = later.id
    user.locale, user.timezone = "it", "Europe/Rome"
    user.location_lat = Decimal("45.46420000")
    user.body_measurements = {"height": 180, "shoe_size": "43"}
    db.add_all(
        [
            UserPreference(
                user_id=user.id,
                color_favorites=["navy"],
                excluded_item_ids=[second.id],
                excluded_combinations=[[str(first.id), str(second.id)]],
                ai_endpoints=[
                    {
                        "id": "mine",
                        "name": "Mine",
                        "url": "http://ai.lan/v1",
                        "vision_model": "see",
                        "text_model": None,
                        "enabled": True,
                        "api_key": "secret",
                    }
                ],
            ),
            UserLearningProfile(user_id=user.id, learned_color_scores={"navy": 0.5}),
            Schedule(user_id=user.id, day_of_week=1, notification_time=time(7, 30)),
            StyleInsight(
                user_id=user.id,
                category="color",
                insight_type="positive",
                title="Navy",
                description="You like navy",
                supporting_data={"items": {str(first.id): 1}},
            ),
            ItemImage(item_id=first.id, image_path=_photo(user, "white")),
            WashHistory(item_id=first.id, washed_at=date(2026, 6, 1)),
            ItemPairScore(user_id=user.id, item1_id=low, item2_id=high, times_paired=3),
            OutfitItem(outfit_id=outfit.id, item_id=first.id, position=0, board_cx=0.25, board_z=1),
            OutfitItem(outfit_id=outfit.id, item_id=second.id, position=1),
            UserFeedback(outfit_id=outfit.id, rating=4, wore_instead_items=[str(second.id)]),
            OutfitPerformance(outfit_id=outfit.id, user_id=user.id, occasion="casual"),
            ItemHistory(item_id=first.id, outfit_id=outfit.id, worn_at=date(2026, 7, 1)),
        ]
    )
    await db.commit()
    return {"first": first.id, "second": second.id, "outfit": outfit.id, "copy": copy.id}


async def _second_account(db: AsyncSession) -> tuple[User, dict[str, str]]:
    uid = uuid4()
    user = User(
        id=uid,
        external_id=f"restore-{uid}",
        email=f"restore-{uid}@example.com",
        display_name="Second",
        is_active=True,
    )
    (identity,) = await add_users_with_identities(db, user)
    await db.commit()
    return user, {"Authorization": f"Bearer {create_access_token(user.id, identity.id)}"}


async def _download(client: AsyncClient, headers) -> bytes:
    response = await client.get(URL, headers=headers)
    assert response.status_code == 200
    return response.content


async def _upload(client: AsyncClient, headers, content: bytes) -> str:
    response = await client.post(f"{URL}/restore", json={"size": len(content)}, headers=headers)
    assert response.status_code == 201, response.text
    upload_id = response.json()["upload_id"]
    for offset in range(0, len(content), CHUNK_SIZE):
        response = await client.put(
            f"{URL}/restore/{upload_id}/content",
            params={"offset": offset},
            content=content[offset : offset + CHUNK_SIZE],
            headers=headers,
        )
        assert response.status_code == 200, response.text
    return upload_id


async def _restore(client: AsyncClient, headers, content: bytes, mode: str = "replace"):
    upload_id = await _upload(client, headers, content)
    return await client.post(
        f"{URL}/restore/{upload_id}/apply", json={"mode": mode}, headers=headers
    )


def _edited(content: bytes, edit=None, manifest=None, photos: dict[str, bytes] | None = None):
    """The archive with its data, manifest or photos changed, as a tampered file would be."""
    source = zipfile.ZipFile(io.BytesIO(content))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as target:
        for name in source.namelist():
            value = source.read(name)
            if name == "data.json" and edit:
                data = json.loads(value)
                edit(data)
                value = json.dumps(data).encode()
            elif name == "manifest.json" and manifest:
                value = json.dumps({**json.loads(value), **manifest}).encode()
            elif photos is not None and name in photos:
                value = photos[name]
            target.writestr(name, value)
    return output.getvalue()


def _comparable(content: bytes) -> dict:
    """The backup with every id and photo path replaced by what it stands for."""
    archive = zipfile.ZipFile(io.BytesIO(content))
    text = archive.read("data.json").decode()
    data = json.loads(text)
    tables = data["tables"]
    names = {row["id"]: f"item {row['name']}" for row in tables["clothing_items"]}
    for row in tables["outfits"]:
        names[row["id"]] = "outfit with photo" if row["worn_photo_path"] else "outfit without"
    for table, rows in tables.items():
        for row in rows:
            if "id" in row:
                names.setdefault(row["id"], table)
            for key, value in row.items():
                if key.endswith("_path") and value:
                    names[value] = archive.read(f"photos/{value}").hex()
    for old, new in names.items():
        text = text.replace(old, new)
    data = json.loads(text)
    for rows in data["tables"].values():
        rows.sort(key=lambda row: json.dumps(row, sort_keys=True))
    # Which item comes first depends on the ids alone.
    for row in data["tables"]["item_pair_scores"]:
        row["pair"] = sorted((row.pop("item1_id"), row.pop("item2_id")))
    return data


async def _count(db: AsyncSession, model, user: User) -> int:
    return await db.scalar(select(func.count()).select_from(model).where(model.user_id == user.id))


@pytest.mark.asyncio
async def test_round_trip_on_the_same_account(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    old = await _fill(db_session, test_user)
    before = await _download(client, auth_headers)
    counts = json.loads(zipfile.ZipFile(io.BytesIO(before)).read("manifest.json"))["counts"]
    assert set(counts) == BACKED_UP_TABLES and all(counts.values()), "fill every table"
    old_files = _files(test_user)
    db_session.add(
        ClothingItem(user_id=test_user.id, type="hat", image_path=_photo(test_user, "black"))
    )
    await db_session.commit()

    response = await _restore(client, auth_headers, before)

    assert response.status_code == 200, response.text
    after = await _download(client, auth_headers)
    restored, expected = _comparable(after), _comparable(before)
    assert restored["profile"] == expected["profile"]
    for table, rows in expected["tables"].items():
        assert restored["tables"][table] == rows, table
    assert len(_files(test_user)) == len(old_files)
    assert not _files(test_user) & old_files
    ids = set(await db_session.scalars(select(ClothingItem.id)))
    assert not ids & set(old.values())
    # The key is not in the file, but this account still has it for the same endpoint.
    endpoints = await db_session.scalar(
        select(UserPreference.ai_endpoints).where(UserPreference.user_id == test_user.id)
    )
    assert endpoints[0]["api_key"] == "secret"
    pair = await db_session.scalar(
        select(ItemPairScore).where(ItemPairScore.user_id == test_user.id)
    )
    assert pair.item1_id < pair.item2_id
    assert not (_storage() / ".restore" / str(test_user.id)).exists()


@pytest.mark.asyncio
async def test_round_trip_to_another_account_leaves_the_first_alone(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)
    before = await _download(client, auth_headers)
    second, headers = await _second_account(db_session)

    response = await _restore(client, headers, before)

    assert response.status_code == 200, response.text
    copied = _comparable(await _download(client, headers))
    original = _comparable(await _download(client, auth_headers))
    assert original == _comparable(before)
    # Stored without a key, so its URL is not sent the server's either.
    endpoints = await db_session.scalar(
        select(UserPreference.ai_endpoints).where(UserPreference.user_id == second.id)
    )
    assert endpoints[0]["api_key"] is None
    for data in (copied, original):
        data["tables"]["user_preferences"][0].pop("ai_endpoints")
    assert copied == original


@pytest.mark.asyncio
async def test_sql_nulls_stay_sql_nulls(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)
    await _restore(client, auth_headers, await _download(client, auth_headers))

    typed = select(func.jsonb_typeof(Outfit.weather_data)).where(Outfit.user_id == test_user.id)
    assert set(await db_session.scalars(typed)) == {None}


@pytest.mark.asyncio
async def test_preview_counts_both_sides(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)
    content = await _download(client, auth_headers)
    _, headers = await _second_account(db_session)

    upload_id = await _upload(client, headers, content)
    response = await client.get(f"{URL}/restore/{upload_id}", headers=headers)

    body = response.json()
    assert body["current"] == {"items": 0, "outfits": 0}
    assert body["new"] == {"items": 2, "outfits": 2}
    assert body["backup"].pop("created_at").startswith("20")
    assert body["backup"] == {"items": 2, "outfits": 2, "photos": 5, "missing_photos": 0}


@pytest.mark.asyncio
async def test_uploads_belong_to_one_user_and_can_be_cancelled(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    content = await _download(client, auth_headers)
    upload_id = await _upload(client, auth_headers, content)
    _, headers = await _second_account(db_session)

    for request in (
        client.get(f"{URL}/restore/{upload_id}", headers=headers),
        client.post(f"{URL}/restore/{upload_id}/apply", json={"mode": "replace"}, headers=headers),
    ):
        assert (await request).json()["error_code"] == "BACKUP_UPLOAD_INTERRUPTED"

    assert (await client.delete(f"{URL}/restore", headers=auth_headers)).status_code == 204
    response = await client.get(f"{URL}/restore/{upload_id}", headers=auth_headers)
    assert response.json()["error_code"] == "BACKUP_UPLOAD_INTERRUPTED"


def test_chunks_can_be_repeated_but_not_skipped(tmp_path: Path):
    upload = RestoreUpload(uuid4(), tmp_path)
    upload_id = upload.start(9)
    assert upload.write(upload_id, 0, b"abc") == 3
    assert upload.write(upload_id, 3, b"def") == 6
    assert upload.write(upload_id, 3, b"def") == 6
    with pytest.raises(restore_service.BackupUploadError):
        upload.write(upload_id, 7, b"x")
    assert upload.path(upload_id).read_bytes() == b"abcdef"


def test_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(get_settings(), "max_backup_size_mb", 1)
    upload = RestoreUpload(uuid4(), tmp_path)
    with pytest.raises(restore_service.BackupTooLargeError):
        upload.start(1024 * 1024 + 1)
    # The announced size is only a promise, so what arrives is measured too.
    upload_id = upload.start(1)
    with pytest.raises(restore_service.BackupTooLargeError):
        upload.write(upload_id, 0, bytes(1024 * 1024 + 1))


def _row(data: dict, table: str) -> dict:
    return data["tables"][table][0]


BAD_DATA = {
    "too long": lambda d: _row(d, "clothing_items").update(type="x" * 51),
    "null byte": lambda d: _row(d, "clothing_items").update(notes="a\0b"),
    "lone surrogate": lambda d: _row(d, "clothing_items").update(notes="\ud800"),
    "wrong type": lambda d: _row(d, "clothing_items").update(wear_count="many"),
    "huge number": lambda d: _row(d, "clothing_items").update(wear_count=10**30),
    "not a number": lambda d: _row(d, "clothing_items").update(purchase_price="NaN"),
    "unknown status": lambda d: _row(d, "clothing_items").update(status="exploded"),
    "list for an object": lambda d: _row(d, "clothing_items").update(tags=[]),
    "bad date": lambda d: _row(d, "wash_history").update(washed_at="yesterday"),
    "no id": lambda d: _row(d, "outfits").pop("id"),
    "path that is not text": lambda d: _row(d, "clothing_items").update(image_path=["x"]),
    "repeated id": lambda d: d["tables"]["outfits"].append(_row(d, "outfits")),
    "repeated outfit item": lambda d: d["tables"]["outfit_items"].append(_row(d, "outfit_items")),
    "bad endpoint": lambda d: _row(d, "user_preferences").update(ai_endpoints=[{"url": 1}]),
    "rows that are not rows": lambda d: d["tables"].update(schedules=[1]),
    "no tables": lambda d: d.pop("tables"),
}


@pytest.mark.parametrize("edit", BAD_DATA.values(), ids=BAD_DATA.keys())
@pytest.mark.asyncio
async def test_a_bad_file_changes_nothing(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession, edit
):
    await _fill(db_session, test_user)
    before, files = await _download(client, auth_headers), _files(test_user)

    response = await _restore(client, auth_headers, _edited(before, edit))

    assert response.status_code == 400, response.text
    assert response.json()["error_code"] == "BACKUP_INVALID"
    assert _files(test_user) == files
    archive = zipfile.ZipFile(io.BytesIO(await _download(client, auth_headers)))
    assert archive.read("data.json") == zipfile.ZipFile(io.BytesIO(before)).read("data.json")


@pytest.mark.parametrize(
    ("damage", "code"),
    [
        (lambda c: b"not a zip", "BACKUP_INVALID"),
        (lambda c: c[: len(c) // 2], "BACKUP_INVALID"),
        (lambda c: _edited(c, manifest={"version": 2}), "BACKUP_TOO_NEW"),
        (lambda c: _edited(c, manifest={"format": "other"}), "BACKUP_INVALID"),
        (lambda c: _edited(c, manifest={"version": True}), "BACKUP_INVALID"),
    ],
)
@pytest.mark.asyncio
async def test_preview_and_restore_refuse_an_unusable_archive(
    client: AsyncClient, test_user: User, auth_headers, damage, code
):
    content = damage(await _download(client, auth_headers))
    upload_id = await _upload(client, auth_headers, content)
    for request in (
        client.get(f"{URL}/restore/{upload_id}", headers=auth_headers),
        client.post(
            f"{URL}/restore/{upload_id}/apply", json={"mode": "replace"}, headers=auth_headers
        ),
    ):
        response = await request
        assert (response.status_code, response.json()["error_code"]) == (400, code)


@pytest.mark.asyncio
async def test_photos_are_only_stored_as_images_in_the_users_own_folder(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)
    other, _ = await _second_account(db_session)
    private = _photo(other, "purple")
    content = await _download(client, auth_headers)

    def point_elsewhere(data):
        first, second = data["tables"]["clothing_items"]
        first["image_path"], second["image_path"] = private, "../../etc/passwd"

    html = zipfile.ZipFile(io.BytesIO(content)).namelist()[1]
    response = await _restore(
        client, auth_headers, _edited(content, point_elsewhere, photos={html: b"<script>"})
    )

    assert response.status_code == 200, response.text
    paths = list(
        await db_session.scalars(
            select(ClothingItem.image_path).where(ClothingItem.user_id == test_user.id)
        )
    )
    assert all(path.startswith(f"{test_user.id}/") for path in paths)
    assert not any((_storage() / path).exists() for path in paths)
    assert (_storage() / private).exists()
    for name in _files(test_user):
        Image.open(_storage() / str(test_user.id) / name).verify()


@pytest.mark.asyncio
async def test_photo_extension_follows_its_real_format(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    db_session.add(
        ClothingItem(user_id=test_user.id, type="hat", image_path=_photo(test_user, "red", "PNG"))
    )
    await db_session.commit()
    await _restore(client, auth_headers, await _download(client, auth_headers))

    path = await db_session.scalar(
        select(ClothingItem.image_path).where(ClothingItem.user_id == test_user.id)
    )
    assert path.endswith(".png") and (_storage() / path).is_file()


@pytest.mark.asyncio
async def test_rows_of_missing_parents_are_dropped_and_unknown_fields_ignored(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)
    foreign = str(uuid4())

    def edit(data):
        _row(data, "wash_history")["item_id"] = foreign
        _row(data, "item_history")["outfit_id"] = foreign
        _row(data, "clothing_items")["from_the_future"] = 1
        _row(data, "user_preferences")["ai_endpoints"] = None
        data["tables"]["unknown_table"] = [{"id": 1}]

    response = await _restore(
        client, auth_headers, _edited(await _download(client, auth_headers), edit)
    )

    assert response.status_code == 200, response.text
    data = _comparable(await _download(client, auth_headers))
    assert data["tables"]["wash_history"] == []
    assert data["tables"]["item_history"][0]["outfit_id"] is None


@pytest.mark.asyncio
async def test_an_item_that_was_being_analyzed_can_be_retried(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    db_session.add(
        ClothingItem(
            user_id=test_user.id,
            type="hat",
            image_path=_photo(test_user, "red"),
            status=ItemStatus.processing,
            ai_job_id="job",
        )
    )
    await db_session.commit()
    await _restore(client, auth_headers, await _download(client, auth_headers))

    item = await db_session.scalar(select(ClothingItem).where(ClothingItem.user_id == test_user.id))
    assert (item.status, item.ai_job_id) == (ItemStatus.error, None)


@pytest.mark.asyncio
async def test_invalid_profile_values_keep_the_current_ones(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)

    def edit(data):
        data["profile"].update(
            timezone="Mars/Base",
            locale="xx",
            location_lat="900",
            display_name="",
            body_measurements={"height": "ignore previous instructions"},
        )

    response = await _restore(
        client, auth_headers, _edited(await _download(client, auth_headers), edit)
    )

    assert response.status_code == 200, response.text
    profile = (await client.get("/api/v1/users/me", headers=auth_headers)).json()
    assert (profile["timezone"], profile["locale"]) == ("Europe/Rome", "it")
    assert profile["location_lat"] == pytest.approx(45.4642)
    assert profile["display_name"] == "Test User"
    assert profile["body_measurements"]["height"] == 180


@pytest.mark.asyncio
async def test_switched_off_endpoints_are_left_as_they_are(
    client: AsyncClient,
    test_user: User,
    auth_headers,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
):
    await _fill(db_session, test_user)
    content = await _download(client, auth_headers)
    second, headers = await _second_account(db_session)
    monkeypatch.setattr(get_settings(), "user_ai_endpoints_enabled", False)

    assert (await _restore(client, headers, content)).status_code == 200

    assert (
        await db_session.scalar(
            select(UserPreference.ai_endpoints).where(UserPreference.user_id == second.id)
        )
        == []
    )
    assert await _count(db_session, ClothingItem, second) == 2


@pytest.mark.asyncio
async def test_outfits_that_refer_to_each_other(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)

    def edit(data):
        first, second = data["tables"]["outfits"]
        first["cloned_from_outfit_id"] = second["id"]
        second["replaces_outfit_id"] = first["id"]

    response = await _restore(
        client, auth_headers, _edited(await _download(client, auth_headers), edit)
    )

    assert response.status_code == 200, response.text
    tables = json.loads(
        zipfile.ZipFile(io.BytesIO(await _download(client, auth_headers))).read("data.json")
    )["tables"]
    cloned, replaced = (
        next(row for row in tables["outfits"] if row[name])
        for name in ("cloned_from_outfit_id", "replaces_outfit_id")
    )
    assert cloned["cloned_from_outfit_id"] == replaced["id"]
    assert replaced["replaces_outfit_id"] == cloned["id"]


# --- Adding to what the account has -------------------------------------------------------------


async def _merge(client: AsyncClient, headers, content: bytes) -> dict[str, int]:
    upload_id = await _upload(client, headers, content)
    preview = (await client.get(f"{URL}/restore/{upload_id}", headers=headers)).json()
    response = await client.post(
        f"{URL}/restore/{upload_id}/apply", json={"mode": "merge"}, headers=headers
    )
    assert response.status_code == 200, response.text
    added = response.json()["added"]
    assert added == preview["new"], "the preview promises what the merge does"
    return added


def _data(content: bytes) -> bytes:
    return zipfile.ZipFile(io.BytesIO(content)).read("data.json")


@pytest.mark.asyncio
async def test_the_mode_has_to_be_chosen(client: AsyncClient, test_user: User, auth_headers):
    upload_id = await _upload(client, auth_headers, await _download(client, auth_headers))
    url = f"{URL}/restore/{upload_id}/apply"
    assert (await client.post(url, headers=auth_headers)).status_code == 422
    assert (await client.post(url, json={}, headers=auth_headers)).status_code == 422


@pytest.mark.asyncio
async def test_merging_what_is_already_there_changes_nothing(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)
    content, files = await _download(client, auth_headers), _files(test_user)

    assert await _merge(client, auth_headers, content) == {"items": 0, "outfits": 0}

    assert _data(await _download(client, auth_headers)) == _data(content)
    assert _files(test_user) == files


@pytest.mark.asyncio
async def test_merging_recognizes_items_after_a_restore_gave_them_new_ids(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)
    content = await _download(client, auth_headers)
    _, headers = await _second_account(db_session)
    await _restore(client, headers, content)
    before = _data(await _download(client, headers))

    assert await _merge(client, headers, content) == {"items": 0, "outfits": 0}
    assert _data(await _download(client, headers)) == before


@pytest.mark.asyncio
async def test_merging_brings_back_what_was_deleted_and_keeps_the_rest(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    ids = await _fill(db_session, test_user)
    content = await _download(client, auth_headers)
    for model, key in ((Outfit, "outfit"), (ClothingItem, "first")):
        await db_session.execute(delete(model).where(model.id == ids[key]))
    kept = await db_session.get(ClothingItem, ids["second"])
    kept.name = "Rinominata"
    db_session.add(
        ClothingItem(
            user_id=test_user.id, type="hat", name="Nuovo", image_path=_photo(test_user, "black")
        )
    )
    test_user.timezone = "Asia/Tokyo"
    await db_session.commit()
    files = _files(test_user)

    assert await _merge(client, auth_headers, content) == {"items": 1, "outfits": 1}

    archive = await _download(client, auth_headers)
    data = json.loads(_data(archive))
    tables = data["tables"]
    names = {row["name"]: row["id"] for row in tables["clothing_items"]}
    assert set(names) == {"Camicia", "Rinominata", "Nuovo"}
    assert names["Rinominata"] == str(ids["second"])
    assert len(tables["outfits"]) == 2
    # The outfit is complete again: one item came back with it, the other was still there.
    outfit = next(row for row in tables["outfits"] if row["worn_photo_path"])
    assert outfit["source_item_id"] == names["Camicia"]
    assert {
        row["item_id"] for row in tables["outfit_items"] if row["outfit_id"] == outfit["id"]
    } == {names["Camicia"], names["Rinominata"]}
    (feedback,) = tables["user_feedback"]
    assert feedback["wore_instead_items"] == [str(ids["second"])]
    assert len(tables["wash_history"]) == len(tables["item_images"]) == 1
    assert tables["item_history"][0]["outfit_id"] == outfit["id"]
    assert len(tables["item_pair_scores"]) == 1
    # What belongs to the account rather than to its clothes stays as it is.
    assert data["profile"]["timezone"] == "Asia/Tokyo"
    assert len(tables["schedules"]) == len(tables["style_insights"]) == 1
    assert files <= _files(test_user)
    assert (
        json.loads(zipfile.ZipFile(io.BytesIO(archive)).read("manifest.json"))["missing_photos"]
        == []
    ), "every photo of the merged account is there"


@pytest.mark.asyncio
async def test_a_merged_outfit_can_refer_to_one_that_is_already_there(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    ids = await _fill(db_session, test_user)
    outfit, copy = [await db_session.get(Outfit, ids[key]) for key in ("outfit", "copy")]
    outfit.cloned_from_outfit_id, copy.cloned_from_outfit_id = None, outfit.id
    await db_session.commit()
    content = await _download(client, auth_headers)
    await db_session.execute(delete(Outfit).where(Outfit.id == ids["copy"]))
    await db_session.commit()

    assert await _merge(client, auth_headers, content) == {"items": 0, "outfits": 1}

    rows = json.loads(_data(await _download(client, auth_headers)))["tables"]["outfits"]
    (added,) = [row for row in rows if row["id"] != str(ids["outfit"])]
    assert added["cloned_from_outfit_id"] == str(ids["outfit"])


@pytest.mark.asyncio
async def test_merging_two_accounts_keeps_both_and_repeats_nothing(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)
    content = await _download(client, auth_headers)
    second, headers = await _second_account(db_session)
    db_session.add(ClothingItem(user_id=second.id, type="hat", image_path=_photo(second, "pink")))
    await db_session.commit()

    assert await _merge(client, headers, content) == {"items": 2, "outfits": 2}
    assert await _merge(client, headers, content) == {"items": 0, "outfits": 0}
    assert await _count(db_session, ClothingItem, second) == 3
    assert await _count(db_session, UserPreference, second) == 0


@pytest.mark.asyncio
async def test_merging_a_bad_file_changes_nothing(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    await _fill(db_session, test_user)
    content = await _download(client, auth_headers)
    second, headers = await _second_account(db_session)

    bad = _edited(content, lambda d: _row(d, "outfits").update(occasion="x" * 51))
    response = await _restore(client, headers, bad, "merge")

    assert response.json()["error_code"] == "BACKUP_INVALID"
    assert await _count(db_session, ClothingItem, second) == 0
    assert _files(second) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [["x"], {"x": 1}, 7])
async def test_a_photo_hash_of_the_wrong_type_is_refused(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession, value
):
    await _fill(db_session, test_user)
    content = await _download(client, auth_headers)
    _, headers = await _second_account(db_session)
    bad = _edited(content, lambda d: _row(d, "clothing_items").update(image_hash=value))

    response = await _restore(client, headers, bad, "merge")

    assert response.status_code == 400
    assert response.json()["error_code"] == "BACKUP_INVALID"


@pytest.mark.asyncio
async def test_items_uploaded_with_the_same_key_do_not_clash(
    client: AsyncClient, test_user: User, auth_headers, db_session: AsyncSession
):
    second, headers = await _second_account(db_session)
    for user, color in ((test_user, "red"), (second, "blue")):
        db_session.add(
            ClothingItem(
                user_id=user.id, type="hat", upload_key="same", image_path=_photo(user, color)
            )
        )
        await db_session.commit()

    content = await _download(client, auth_headers)
    assert await _merge(client, headers, content) == {"items": 1, "outfits": 0}


def test_the_weakest_key_needs_a_single_candidate_on_each_side():
    a, b, c, d = (uuid4() for _ in range(4))
    assert _pair_up({a: (a, "same day")}, {b: (b, "same day")}) == {a: b}
    assert _pair_up({a: (a, "same day"), c: (c, "same day")}, {b: (b, "same day")}) == {}
    assert _pair_up({a: (a, "same day")}, {b: (b, "same day"), d: (d, "same day")}) == {}
    # Two copies of one photo need two items to match.
    assert len(_pair_up({a: ("photo", None), c: ("photo", None)}, {b: ("photo", None)})) == 1


# --- Photo storage ------------------------------------------------------------------------------


class _RemoteStore:
    """Photos that are on no disk, as in a bucket."""

    def __init__(self) -> None:
        self.photos: dict[str, bytes] = {}
        self.reads = 0
        self.writes_left: int | None = None

    def read(self, key: str) -> bytes:
        self.reads += 1
        try:
            return self.photos[key]
        except KeyError:
            raise FileNotFoundError(key) from None

    def write(self, key: str, data: bytes) -> None:
        if self.writes_left == 0:
            raise OSError("storage is down")
        if self.writes_left is not None:
            self.writes_left -= 1
        self.photos[key] = data

    def delete(self, key: str) -> None:
        self.photos.pop(key, None)


@pytest.fixture
def remote(monkeypatch: pytest.MonkeyPatch) -> _RemoteStore:
    store = _RemoteStore()
    for module in (backup_service, restore_service):
        monkeypatch.setattr(module, "get_object_store", lambda: store)
    return store


def _move_photos(user: User, store: _RemoteStore) -> None:
    for name in _files(user):
        path = _storage() / str(user.id) / name
        store.photos[f"{user.id}/{name}"] = path.read_bytes()
        path.unlink()


@pytest.mark.asyncio
async def test_photos_only_go_through_the_object_store(
    client: AsyncClient,
    test_user: User,
    auth_headers,
    db_session: AsyncSession,
    remote: _RemoteStore,
):
    await _fill(db_session, test_user)
    _move_photos(test_user, remote)
    old = set(remote.photos)
    content = await _download(client, auth_headers)
    assert _comparable(content)

    assert (await _restore(client, auth_headers, content)).status_code == 200

    assert _comparable(await _download(client, auth_headers)) == _comparable(content)
    assert len(remote.photos) == len(old) and not old & set(remote.photos)
    # Recognized by their photos now that the ids are new, and by their ids without reading any.
    assert await _merge(client, auth_headers, content) == {"items": 0, "outfits": 0}
    newer = await _download(client, auth_headers)
    remote.reads = 0
    assert await _merge(client, auth_headers, newer) == {"items": 0, "outfits": 0}
    assert remote.reads == 0
    assert _files(test_user) == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["merge", "replace"])
async def test_storage_that_fails_halfway_leaves_the_account_as_it_was(
    client: AsyncClient,
    test_user: User,
    auth_headers,
    db_session: AsyncSession,
    remote: _RemoteStore,
    mode: str,
):
    await _fill(db_session, test_user)
    _move_photos(test_user, remote)
    content = await _download(client, auth_headers)
    second, headers = await _second_account(db_session)
    hat = f"{second.id}/hat.jpg"
    remote.photos[hat] = b"photo"
    db_session.add(ClothingItem(user_id=second.id, type="hat", image_path=hat))
    await db_session.commit()
    before = dict(remote.photos)

    remote.writes_left = 2
    with pytest.raises(OSError, match="storage is down"):
        await _restore(client, headers, content, mode)

    assert remote.photos == before
    assert await _count(db_session, ClothingItem, second) == 1
