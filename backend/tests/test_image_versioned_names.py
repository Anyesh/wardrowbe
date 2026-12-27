import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus
from app.models.user import User
from app.services.ai_service import ClothingTags
from app.services.image_service import ImageService
from app.workers.background_removal import remove_item_background_job
from app.workers.rotation import rotate_item_image_job
from app.workers.tagging import tag_item_image
from tests.image_helpers import stored_image_file

JOB_ID = "versioned-names-job"
GREEN = (10, 200, 30)
BLUE = (0, 0, 255)
VARIANT_FIELDS = ("image_path", "medium_path", "thumbnail_path")


def _jpeg_bytes(size: tuple[int, int] = (400, 600)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, GREEN).save(buf, format="JPEG")
    return buf.getvalue()


def _mock_provider():
    provider = MagicMock()
    provider.remove.side_effect = lambda img: Image.new("RGBA", img.size, (*BLUE, 255))
    return provider


def _pixel(path: str) -> tuple[int, int, int]:
    return Image.open(stored_image_file(path)).convert("RGB").getpixel((5, 5))


def _close(a: tuple, b: tuple, tolerance: int = 20) -> bool:
    return all(abs(x - y) <= tolerance for x, y in zip(a, b, strict=True))


def _exists(path: str) -> bool:
    return stored_image_file(path).exists()


async def _make_item(db_session: AsyncSession, user: User, **overrides) -> ClothingItem:
    paths = await ImageService().process_and_store(
        user_id=user.id, image_data=_jpeg_bytes(), original_filename="test.jpg"
    )
    values = {
        "user_id": user.id,
        "type": "shirt",
        "image_path": paths["image_path"],
        "medium_path": paths["medium_path"],
        "thumbnail_path": paths["thumbnail_path"],
        "image_hash": paths["image_hash"],
        "status": ItemStatus.ready,
        **overrides,
    }
    item = ClothingItem(**values)
    db_session.add(item)
    await db_session.commit()
    await db_session.refresh(item)
    return item


async def _paths(db_session: AsyncSession, item_id) -> dict[str, str | None]:
    row = (
        await db_session.execute(
            select(
                ClothingItem.image_path,
                ClothingItem.medium_path,
                ClothingItem.thumbnail_path,
                ClothingItem.original_image_path,
            ).where(ClothingItem.id == item_id)
        )
    ).one()
    return row._asdict()


async def _claim(db_session: AsyncSession, item_id, kind: str) -> None:
    await db_session.execute(
        update(ClothingItem)
        .where(ClothingItem.id == item_id)
        .values(status=ItemStatus.processing, processing_kind=kind, ai_job_id=JOB_ID)
    )
    await db_session.commit()


async def _run_rotate_job(db_session: AsyncSession, item_id) -> dict:
    await _claim(db_session, item_id, "rotate")
    with (
        patch("app.workers.rotation.get_db_session", return_value=db_session),
        patch.object(db_session, "close", new_callable=AsyncMock),
    ):
        return await rotate_item_image_job({"job_id": JOB_ID}, str(item_id), "cw")


async def _run_remove_background_job(db_session: AsyncSession, item_id) -> dict:
    await _claim(db_session, item_id, "background_removal")
    with (
        patch("app.services.background_removal.get_provider", return_value=_mock_provider()),
        patch("app.workers.background_removal.get_db_session", return_value=db_session),
        patch.object(db_session, "close", new_callable=AsyncMock),
    ):
        return await remove_item_background_job({"job_id": JOB_ID}, str(item_id), "#0000ff")


def _assert_every_variant_renamed(before: dict, after: dict) -> None:
    for field in VARIANT_FIELDS:
        assert after[field] != before[field], field
        assert _exists(after[field]), field
    assert len({after[field] for field in VARIANT_FIELDS}) == 3


class TestRotateEndpoint:
    @pytest.mark.asyncio
    async def test_rotation_gives_new_file_names_and_removes_the_old_files(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user)
        before = await _paths(db_session, item.id)

        response = await client.post(f"/api/v1/items/{item.id}/rotate", headers=auth_headers)

        assert response.status_code == 200
        after = await _paths(db_session, item.id)
        _assert_every_variant_renamed(before, after)
        for field in VARIANT_FIELDS:
            assert not _exists(before[field]), field
        assert Image.open(stored_image_file(after["image_path"])).size == (600, 400)
        body = response.json()
        assert body["thumbnail_url"].startswith(f"/api/v1/images/{after['thumbnail_path']}?")
        assert body["image_url"].startswith(f"/api/v1/images/{after['image_path']}?")

    @pytest.mark.asyncio
    async def test_the_new_signed_url_serves_the_rotated_thumbnail(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user)

        response = await client.post(f"/api/v1/items/{item.id}/rotate", headers=auth_headers)
        served = await client.get(response.json()["thumbnail_url"])

        assert served.status_code == 200
        width, height = Image.open(BytesIO(served.content)).size
        assert width > height


class TestRotateJob:
    @pytest.mark.asyncio
    async def test_rotation_job_gives_new_file_names_and_removes_the_old_files(
        self, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user)
        before = await _paths(db_session, item.id)

        result = await _run_rotate_job(db_session, item.id)

        assert result["status"] == "success"
        after = await _paths(db_session, item.id)
        _assert_every_variant_renamed(before, after)
        for field in VARIANT_FIELDS:
            assert not _exists(before[field]), field
        assert Image.open(stored_image_file(after["image_path"])).size == (600, 400)

    @pytest.mark.asyncio
    async def test_a_photo_replaced_during_the_job_is_kept(
        self, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user)
        replacement = await ImageService().process_and_store(
            user_id=test_user.id, image_data=_jpeg_bytes(), original_filename="new.jpg"
        )
        written: dict[str, str] = {}
        real_to_thread = asyncio.to_thread

        async def rotate_while_the_photo_is_replaced(func, *args, **kwargs):
            written.update(await real_to_thread(func, *args, **kwargs))
            await db_session.execute(
                update(ClothingItem)
                .where(ClothingItem.id == item.id)
                .values(**{field: replacement[field] for field in VARIANT_FIELDS})
            )
            return written

        with patch(
            "app.workers.rotation.asyncio",
            SimpleNamespace(to_thread=rotate_while_the_photo_is_replaced),
        ):
            result = await _run_rotate_job(db_session, item.id)

        assert result["status"] == "success"
        after = await _paths(db_session, item.id)
        for field in VARIANT_FIELDS:
            assert after[field] == replacement[field], field
            assert _exists(replacement[field]), field
            assert not _exists(written[field]), field


class TestRemoveBackgroundJob:
    @pytest.mark.asyncio
    async def test_removal_gives_new_file_names_and_keeps_the_original_as_backup(
        self, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user)
        before = await _paths(db_session, item.id)
        original_bytes = stored_image_file(before["image_path"]).read_bytes()

        result = await _run_remove_background_job(db_session, item.id)

        assert result["status"] == "success"
        after = await _paths(db_session, item.id)
        _assert_every_variant_renamed(before, after)
        assert _close(_pixel(after["thumbnail_path"]), BLUE)
        assert not _exists(before["medium_path"])
        assert not _exists(before["thumbnail_path"])
        backup = after["original_image_path"]
        assert backup not in {after[field] for field in VARIANT_FIELDS}
        assert stored_image_file(backup).read_bytes() == original_bytes

    @pytest.mark.asyncio
    async def test_a_second_removal_removes_the_first_result_and_keeps_the_backup(
        self, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user)
        await _run_remove_background_job(db_session, item.id)
        first = await _paths(db_session, item.id)

        result = await _run_remove_background_job(db_session, item.id)

        assert result["status"] == "success"
        second = await _paths(db_session, item.id)
        _assert_every_variant_renamed(first, second)
        for field in VARIANT_FIELDS:
            assert not _exists(first[field]), field
        assert second["original_image_path"] == first["original_image_path"]
        assert _close(_pixel(second["original_image_path"]), GREEN)


class TestRestoreOriginal:
    @pytest.mark.asyncio
    async def test_restore_gives_new_file_names_and_removes_processed_files_and_backup(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user)
        await _run_remove_background_job(db_session, item.id)
        processed = await _paths(db_session, item.id)

        response = await client.post(
            f"/api/v1/items/{item.id}/restore-original", headers=auth_headers
        )

        assert response.status_code == 200
        restored = await _paths(db_session, item.id)
        _assert_every_variant_renamed(processed, restored)
        assert restored["original_image_path"] is None
        assert _close(_pixel(restored["thumbnail_path"]), GREEN)
        for field in VARIANT_FIELDS:
            assert not _exists(processed[field]), field
        assert not _exists(processed["original_image_path"])
        assert response.json()["thumbnail_url"].startswith(
            f"/api/v1/images/{restored['thumbnail_path']}?"
        )


class TestRotateKeepsTheBackup:
    @pytest.mark.asyncio
    async def test_restore_still_works_after_a_rotate(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user)
        await _run_remove_background_job(db_session, item.id)
        backup = (await _paths(db_session, item.id))["original_image_path"]

        rotated = await client.post(f"/api/v1/items/{item.id}/rotate", headers=auth_headers)
        assert rotated.status_code == 200
        assert (await _paths(db_session, item.id))["original_image_path"] == backup
        assert _exists(backup)

        await _run_rotate_job(db_session, item.id)
        assert _exists(backup)

        restored = await client.post(
            f"/api/v1/items/{item.id}/restore-original", headers=auth_headers
        )
        assert restored.status_code == 200
        assert _close(_pixel((await _paths(db_session, item.id))["thumbnail_path"]), GREEN)


class TestQueuedTaggingAfterABackgroundRemoval:
    @pytest.mark.asyncio
    async def test_tagging_queued_with_the_old_photo_analyses_the_current_one(
        self, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user, type="unknown")
        queued_path = str(stored_image_file(item.image_path))
        await _run_remove_background_job(db_session, item.id)
        current = (await _paths(db_session, item.id))["image_path"]
        assert _exists(item.image_path)
        await db_session.execute(
            update(ClothingItem)
            .where(ClothingItem.id == item.id)
            .values(status=ItemStatus.processing, processing_kind=None, ai_job_id=None)
        )
        await db_session.commit()
        analysed: list[bytes] = []

        class StubAI:
            def __init__(self, *args, **kwargs):
                pass

            async def analyze_image(self, data, locale="en", extra_images=()):
                analysed.append(data)
                return ClothingTags(type="shirt", primary_color="blue", colors=["blue"])

        with (
            patch("app.workers.tagging.AIService", StubAI),
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await tag_item_image({"job_try": 1}, str(item.id), queued_path)

        assert result["status"] == "success"
        assert analysed == [stored_image_file(current).read_bytes()]


class TestQueuedTaggingAfterARotate:
    @pytest.mark.asyncio
    async def test_tagging_queued_before_a_rotate_analyses_the_rotated_photo(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user, type="unknown")
        queued_path = str(stored_image_file(item.image_path))
        await client.post(f"/api/v1/items/{item.id}/rotate", headers=auth_headers)
        rotated = (await _paths(db_session, item.id))["image_path"]
        await db_session.execute(
            update(ClothingItem)
            .where(ClothingItem.id == item.id)
            .values(status=ItemStatus.processing)
        )
        await db_session.commit()
        analysed: list[bytes] = []

        class StubAI:
            def __init__(self, *args, **kwargs):
                pass

            async def analyze_image(self, data, locale="en", extra_images=()):
                analysed.append(data)
                return ClothingTags(type="shirt", primary_color="blue", colors=["blue"])

        with (
            patch("app.workers.tagging.AIService", StubAI),
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await tag_item_image({"job_try": 1}, str(item.id), queued_path)

        assert result["status"] == "success"
        assert analysed == [stored_image_file(rotated).read_bytes()]


def _stored_files() -> set:
    root = stored_image_file()
    return {path for path in root.rglob("*") if path.is_file()}


class TestReplaceWhileAnImageJobRuns:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["rotate", "background_removal"])
    async def test_is_refused_before_the_new_photo_is_stored(
        self,
        client: AsyncClient,
        auth_headers,
        db_session: AsyncSession,
        test_user: User,
        kind: str,
    ):
        item = await _make_item(db_session, test_user)
        await _claim(db_session, item.id, kind)
        before = await _paths(db_session, item.id)
        files_before = _stored_files()

        response = await client.put(
            f"/api/v1/items/{item.id}/image",
            files={"image": ("new.jpg", _jpeg_bytes(), "image/jpeg")},
            headers=auth_headers,
        )

        assert response.status_code == 409
        assert response.json()["error_code"] == "ITEM_BUSY"
        assert await _paths(db_session, item.id) == before
        assert _stored_files() == files_before

    @pytest.mark.asyncio
    async def test_replaces_the_photo_when_no_job_runs(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user: User
    ):
        item = await _make_item(db_session, test_user)
        before = await _paths(db_session, item.id)

        response = await client.put(
            f"/api/v1/items/{item.id}/image",
            files={"image": ("new.jpg", _jpeg_bytes(), "image/jpeg")},
            headers=auth_headers,
        )

        assert response.status_code == 200
        after = await _paths(db_session, item.id)
        _assert_every_variant_renamed(before, after)
        assert all(_exists(after[field]) for field in VARIANT_FIELDS)
        assert not any(_exists(before[field]) for field in VARIANT_FIELDS)


class TestPhotoChangeWhileAnImageJobRuns:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("kind", ["rotate", "background_removal"])
    @pytest.mark.parametrize("action", ["rotate", "restore-original"])
    async def test_is_refused_and_leaves_the_files_alone(
        self,
        client: AsyncClient,
        auth_headers,
        db_session: AsyncSession,
        test_user: User,
        kind: str,
        action: str,
    ):
        item = await _make_item(db_session, test_user)
        await _run_remove_background_job(db_session, item.id)
        await _claim(db_session, item.id, kind)
        before = await _paths(db_session, item.id)

        response = await client.post(f"/api/v1/items/{item.id}/{action}", headers=auth_headers)

        assert response.status_code == 409
        assert response.json()["error_code"] == "ITEM_BUSY"
        assert await _paths(db_session, item.id) == before
        for path in before.values():
            assert _exists(path), path
