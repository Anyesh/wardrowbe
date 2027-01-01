"""Bulk upload with group_keys: several photos of one garment become one item."""

from io import BytesIO
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from PIL import Image, ImageDraw
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.item import ClothingItem, ItemStatus
from app.services.image_service import ImageService
from app.services.item_service import ItemService
from tests.image_helpers import stored_image_file

URL = "/api/v1/items/bulk"
BAD = b"not an image"


def _photo(index: int) -> bytes:
    """A coarse block pattern per index, so each photo gets its own perceptual hash."""
    image = Image.new("RGB", (128, 128), (15, 15, 20))
    draw = ImageDraw.Draw(image)
    for bit in range(16):
        if (index >> bit) & 1:
            x, y = (bit % 4) * 32, (bit // 4) * 32
            draw.rectangle([x, y, x + 30, y + 30], fill=(235, 235, 240))
    buffer = BytesIO()
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


def _damaged_png() -> bytes:
    """Has a readable header, so it passes validation, but its pixels cannot be decoded."""
    buffer = BytesIO()
    Image.effect_noise((400, 400), 90).save(buffer, format="PNG")
    data = bytearray(buffer.getvalue())
    second_block = data.index(b"IDAT", data.index(b"IDAT") + 4)
    data[second_block : second_block + 4] = b"\0\0\0\0"
    return bytes(data)


@pytest.fixture
def redis():
    pool = AsyncMock()
    pool.enqueue_job.return_value.job_id = "job"
    with patch("app.api.items.create_pool", AsyncMock(return_value=pool)):
        yield pool


@pytest.fixture
def upload(client: AsyncClient, auth_headers, redis):
    async def _upload(photos, groups, keys=None, **data):
        files = [
            ("images", (f"{i}.png", photo, "image/png"))
            if photo.startswith(b"\x89PNG")
            else ("images", (f"{i}.jpg", photo, "image/jpeg"))
            for i, photo in enumerate(photos)
        ]
        form = {"group_keys": groups, **data}
        if keys:
            form["upload_keys"] = keys
        return await client.post(URL, files=files, data=form, headers=auth_headers)

    return _upload


@pytest.fixture
def user_id(test_user):
    # Read up front: a rollback in the request expires test_user, which shares its session.
    return test_user.id


async def _items(db: AsyncSession, user_id) -> list[ClothingItem]:
    result = await db.execute(
        select(ClothingItem)
        .where(ClothingItem.user_id == user_id)
        .options(selectinload(ClothingItem.additional_images))
        .order_by(ClothingItem.created_at)
        .execution_options(populate_existing=True)
    )
    return list(result.scalars())


def _stored_files(user_id) -> set[str]:
    folder = stored_image_file(str(user_id))
    return {path.name for path in folder.iterdir()} if folder.exists() else set()


class TestGroupedUpload:
    @pytest.mark.asyncio
    async def test_one_item_per_group_with_the_rest_as_extra_photos(
        self, upload, db_session, user_id
    ):
        response = await upload([_photo(i) for i in (1, 2, 3, 4)], ["a", "a", "a", ""])

        body = response.json()
        assert response.status_code == 201
        assert (body["total"], body["successful"], body["failed"]) == (4, 4, 0)
        ids = [r["item"]["id"] for r in body["results"]]
        assert ids[0] == ids[1] == ids[2] != ids[3]
        assert len(body["results"][0]["item"]["additional_images"]) == 2
        grouped, single = await _items(db_session, user_id)
        assert [image.position for image in grouped.additional_images] == [0, 1]
        assert single.additional_images == []
        hashes = [ImageService().compute_phash(_photo(i), "x.jpg") for i in (1, 2, 3)]
        assert grouped.image_hash == hashes[0]
        stored = [
            ImageService().compute_phash(stored_image_file(i.image_path).read_bytes(), i.image_path)
            for i in grouped.additional_images
        ]
        assert stored == hashes[1:]

    @pytest.mark.asyncio
    async def test_results_stay_in_file_order_when_groups_interleave(
        self, upload, db_session, user_id
    ):
        response = await upload([_photo(i) for i in (1, 2, 3, 4)], ["a", "b", "a", "b"])

        results = response.json()["results"]
        assert [r["filename"] for r in results] == ["0.jpg", "1.jpg", "2.jpg", "3.jpg"]
        assert results[0]["item"]["id"] == results[2]["item"]["id"]
        assert results[1]["item"]["id"] == results[3]["item"]["id"]
        assert len(await _items(db_session, user_id)) == 2

    @pytest.mark.asyncio
    async def test_one_analysis_is_queued_after_every_photo_is_saved(
        self, upload, redis, session_maker, user_id
    ):
        seen_by_worker = []

        async def enqueue(_job, item_id, image_key, **_kwargs):
            # A connection of its own, like the worker's: it only sees what was committed.
            async with session_maker() as session:
                items = await _items(session, user_id)
            assert image_key == items[0].image_path
            seen_by_worker.append(
                [(str(item.id) == item_id, len(item.additional_images)) for item in items]
            )
            return AsyncMock(job_id="job")

        redis.enqueue_job.side_effect = enqueue

        await upload([_photo(1), _photo(2)], ["a", "a"])

        assert seen_by_worker == [[(True, 1)]]

    @pytest.mark.asyncio
    async def test_a_retried_group_creates_nothing_new(self, upload, db_session, user_id):
        photos, keys = [_photo(1), _photo(2)], ["k1", "k2"]
        first = await upload(photos, ["a", "a"], keys)
        files = _stored_files(user_id)
        retry = await upload(photos, ["a", "a"], keys)

        item_id = first.json()["results"][0]["item"]["id"]
        for result in retry.json()["results"]:
            assert (result["success"], result["duplicate"]) == (True, True)
            assert result["existing_item_id"] == item_id
        (item,) = await _items(db_session, user_id)
        assert len(item.additional_images) == 1
        assert _stored_files(user_id) == files

    @pytest.mark.asyncio
    async def test_a_bad_main_photo_gives_its_place_to_the_next(self, upload, db_session, user_id):
        response = await upload([BAD, _photo(1), _photo(2)], ["a"] * 3, ["k0", "k1", "k2"])

        results = response.json()["results"]
        assert [r["success"] for r in results] == [False, True, True]
        assert results[0]["error_code"] == "unsupported_format"
        (item,) = await _items(db_session, user_id)
        assert item.upload_key == "k1"
        assert len(item.additional_images) == 1

    @pytest.mark.asyncio
    async def test_a_group_whose_main_photo_is_in_the_wardrobe_is_not_added_twice(
        self, upload, db_session, user_id
    ):
        await upload([_photo(1)], [""])
        files = _stored_files(user_id)
        response = await upload([_photo(1), _photo(2)], ["a", "a"])

        assert [r["error_code"] for r in response.json()["results"]] == [
            "duplicate",
            "main_photo_duplicate",
        ]
        assert response.json()["failed"] == 2
        assert len(await _items(db_session, user_id)) == 1
        assert _stored_files(user_id) == files

    @pytest.mark.asyncio
    async def test_a_storage_failure_leaves_nothing_of_the_group_behind(
        self, upload, db_session, user_id
    ):
        real, calls = ImageService.process_and_store, []

        async def flaky(self, **kwargs):
            calls.append(kwargs["original_filename"])
            if kwargs["original_filename"] == "2.jpg":
                raise OSError("disk full")
            return await real(self, **kwargs)

        with patch.object(ImageService, "process_and_store", flaky):
            response = await upload([_photo(i) for i in (1, 2, 3)], ["", "a", "a"])

        assert calls == ["0.jpg", "1.jpg", "2.jpg"]
        results = response.json()["results"]
        assert [r["success"] for r in results] == [True, False, False]
        assert {r["error_code"] for r in results[1:]} == {"processing_failed"}
        (only,) = await _items(db_session, user_id)
        assert _stored_files(user_id) == {
            path.split("/")[-1] for path in (only.image_path, only.medium_path, only.thumbnail_path)
        }

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reached_the_database", [True, False])
    async def test_a_failed_commit_never_leaves_an_item_without_its_files(
        self, upload, db_session, user_id, reached_the_database
    ):
        commit = AsyncSession.commit

        async def flaky_commit(session):
            has_item = any(isinstance(row, ClothingItem) for row in session.identity_map.values())
            if has_item and not failures:
                failures.append(True)
                if reached_the_database:
                    await commit(session)
                raise ConnectionError("connection lost")
            await commit(session)

        failures: list[bool] = []
        with patch.object(AsyncSession, "commit", flaky_commit):
            response = await upload([_photo(1), _photo(2)], ["a", "a"], ["k1", "k2"])

        assert failures == [True]
        results = response.json()["results"]
        items = await _items(db_session, user_id)
        if reached_the_database:
            assert [r["success"] for r in results] == [True, True]
            [item] = items
            paths = [item.image_path, *(i.image_path for i in item.additional_images)]
            assert len(paths) == 2
            assert all(stored_image_file(path).exists() for path in paths)
        else:
            assert [r["error_code"] for r in results] == ["processing_failed"] * 2
            assert items == []
            assert _stored_files(user_id) == set()

    @pytest.mark.asyncio
    async def test_a_photo_that_cannot_be_decoded_is_left_out(self, upload, db_session, user_id):
        response = await upload([_photo(1), _damaged_png(), _photo(2)], ["a", "a", "a"])

        results = response.json()["results"]
        assert [r.get("error_code") for r in results] == [None, "invalid_image", None]
        [item] = await _items(db_session, user_id)
        assert len(item.additional_images) == 1

    @pytest.mark.asyncio
    async def test_a_main_photo_owned_twice_is_still_just_a_duplicate(
        self, upload, db_session, user_id
    ):
        await upload([_photo(1), _photo(2)], ["", ""])
        first, second = await _items(db_session, user_id)
        second.image_hash = first.image_hash
        await db_session.commit()

        response = await upload([_photo(1), _photo(3)], ["a", "a"])

        codes = [r["error_code"] for r in response.json()["results"]]
        assert codes == ["duplicate", "main_photo_duplicate"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("in_bulk", [True, False])
    async def test_deleting_the_item_deletes_its_extra_photos_too(
        self, upload, client, auth_headers, user_id, in_bulk
    ):
        response = await upload([_photo(1), _photo(2), _photo(3)], ["a", "a", "a"])
        item_id = response.json()["results"][0]["item"]["id"]
        assert len(_stored_files(user_id)) == 9

        if in_bulk:
            await client.post(
                "/api/v1/items/bulk/delete", json={"item_ids": [item_id]}, headers=auth_headers
            )
        else:
            await client.delete(f"/api/v1/items/{item_id}", headers=auth_headers)

        assert _stored_files(user_id) == set()

    @pytest.mark.asyncio
    async def test_losing_a_race_for_the_same_group_keeps_the_winner(
        self, upload, db_session, user_id
    ):
        await upload([_photo(1), _photo(2)], ["a", "a"], ["k1", "k2"])
        files = _stored_files(user_id)
        real, calls = ItemService.find_by_upload_key, []

        async def blind_at_first(self, user_id, key):
            calls.append(key)
            return None if len(calls) <= 2 else await real(self, user_id, key)

        with (
            patch.object(ItemService, "find_by_upload_key", blind_at_first),
            patch.object(ItemService, "find_duplicate_by_hash", AsyncMock(return_value=None)),
        ):
            response = await upload([_photo(1), _photo(2)], ["a", "a"], ["k1", "k2"])

        assert [r["duplicate"] for r in response.json()["results"]] == [True, True]
        assert len(await _items(db_session, user_id)) == 1
        assert _stored_files(user_id) == files

    @pytest.mark.asyncio
    async def test_skipping_ai_leaves_the_group_ready_and_untagged(
        self, upload, redis, db_session, user_id
    ):
        await upload([_photo(1), _photo(2)], ["a", "a"], skip_ai="true")

        (item,) = await _items(db_session, user_id)
        assert item.status == ItemStatus.ready
        assert len(item.additional_images) == 1
        redis.enqueue_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_group_keys_upload_every_photo_as_its_own_item(
        self, upload, db_session, user_id
    ):
        await upload([_photo(1), _photo(2)], ["", ""])

        assert len(await _items(db_session, user_id)) == 2

    @pytest.mark.asyncio
    async def test_more_photos_than_an_item_holds_is_refused(self, upload, db_session, user_id):
        response = await upload([_photo(i) for i in range(1, 7)], ["a"] * 6)

        assert response.status_code == 400
        assert response.json()["error_code"] == "MAX_ADDITIONAL_IMAGES"
        assert await _items(db_session, user_id) == []

    @pytest.mark.asyncio
    async def test_group_keys_must_match_the_files(self, upload):
        response = await upload([_photo(1), _photo(2)], ["a"])

        assert response.status_code == 400
        assert response.json()["error_code"] == "UPLOAD_KEYS_MISMATCH"

    @pytest.mark.asyncio
    async def test_one_group_fits_whatever_the_bulk_limit_but_two_do_not(
        self, upload, db_session, user_id, monkeypatch
    ):
        """A group cannot be sent in parts, so a low limit must not lock it out."""
        from app.api import items

        monkeypatch.setattr(items.settings, "max_bulk_upload_count", 2)
        alone = await upload([_photo(i) for i in (1, 2, 3)], ["a"] * 3)
        together = await upload([_photo(i) for i in (4, 5, 6, 7)], ["a", "a", "b", "b"])

        assert alone.status_code == 201
        assert together.json()["error_code"] == "BULK_LIMIT_EXCEEDED"
        assert len(await _items(db_session, user_id)) == 1
