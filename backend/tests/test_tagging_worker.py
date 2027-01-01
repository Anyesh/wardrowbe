import json
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemImage, ItemStatus
from app.services.ai_service import (
    AIDisabledError,
    AIResponseTruncatedError,
    AIService,
    AIUnusableResponseError,
    ClothingTags,
    _AIProviderResponseError,
)
from app.services.filesystem_storage import FileSystemStorage
from app.workers.tagging import analysis_failure, tag_item_image, update_item_status_to_error
from tests.test_error_codes import ERRORS_EN, icu_arguments

FAILURE = {"error": "boom", "error_code": "AI_ANALYSIS_FAILED", "error_params": {}}
AI_REQUEST = httpx.Request("POST", "http://ai.test/v1/chat/completions")


async def _get_item(db_session: AsyncSession, item_id) -> ClothingItem:
    result = await db_session.execute(select(ClothingItem).where(ClothingItem.id == item_id))
    return result.scalar_one()


class TestUpdateItemStatusToError:
    @pytest.mark.asyncio
    async def test_flips_processing_item_to_error(self, db_session: AsyncSession, test_user):
        item = ClothingItem(
            user_id=test_user.id,
            type="shirt",
            image_path="test/a.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.commit()

        ctx: dict = {}
        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            await update_item_status_to_error(ctx, str(item.id), FAILURE)

        refreshed = await _get_item(db_session, item.id)
        assert refreshed.status == ItemStatus.error
        assert refreshed.ai_raw_response == FAILURE

    @pytest.mark.asyncio
    async def test_noop_when_item_already_moved_past_processing(
        self, db_session: AsyncSession, test_user
    ):
        item = ClothingItem(
            user_id=test_user.id,
            type="shirt",
            image_path="test/b.jpg",
            status=ItemStatus.ready,
        )
        db_session.add(item)
        await db_session.commit()

        ctx: dict = {}
        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            await update_item_status_to_error(ctx, str(item.id), FAILURE)

        refreshed = await _get_item(db_session, item.id)
        assert refreshed.status == ItemStatus.ready
        assert refreshed.ai_raw_response is None


FAILURES = [
    (
        AIResponseTruncatedError("cut off", retryable=False, max_tokens=4096),
        "AI_RESPONSE_EMPTY",
        {"max_tokens": 4096},
    ),
    (_AIProviderResponseError("model qwen2.5vl not found"), "AI_PROVIDER_ERROR", {}),
    (AIUnusableResponseError("AI returned nothing usable"), "AI_RESPONSE_UNUSABLE", {}),
    (
        httpx.HTTPStatusError(
            "404 Not Found", request=AI_REQUEST, response=httpx.Response(404, request=AI_REQUEST)
        ),
        "AI_HTTP_ERROR",
        {"status": 404},
    ),
    (httpx.ReadTimeout("timed out", request=AI_REQUEST), "AI_TIMEOUT", {}),
    (httpx.DecodingError("bad gzip", request=AI_REQUEST), "AI_RESPONSE_UNUSABLE", {}),
    (httpx.ConnectError("refused", request=AI_REQUEST), "AI_UNREACHABLE", {}),
    (TimeoutError(), "ANALYSIS_TIMED_OUT", {}),
    (AIDisabledError("Internal AI is disabled"), "AI_VISION_DISABLED", {}),
    (ValueError("boom"), "AI_ANALYSIS_FAILED", {}),
]


class TestAnalysisFailure:
    @pytest.mark.parametrize(
        ("exc", "code", "params"), FAILURES, ids=[code for _, code, _ in FAILURES]
    )
    def test_each_failure_gets_a_code_with_its_message_arguments(self, exc, code, params):
        catalog = json.loads(ERRORS_EN.read_text())

        failure = analysis_failure(exc)

        assert failure["error_code"] == code
        assert failure["error_params"] == params
        assert set(params) == icu_arguments(catalog[code])
        assert failure["error"]

    def test_provider_reply_stays_in_the_english_text(self):
        failure = analysis_failure(_AIProviderResponseError("model qwen2.5vl not found"))

        assert failure["error"] == "model qwen2.5vl not found"

    def test_empty_message_falls_back_to_the_exception_name(self):
        assert analysis_failure(TimeoutError())["error"] == "TimeoutError"

    def test_another_missing_file_is_not_reported_as_the_photo(self):
        failure = analysis_failure(FileNotFoundError(2, "No such file", "/etc/ssl/missing-ca.pem"))

        assert failure["error_code"] == "AI_ANALYSIS_FAILED"

    def test_result_is_json_serializable(self):
        for exc, _, _ in FAILURES:
            json.dumps(analysis_failure(exc))


class TestMissingPhoto:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("foreign_image_exists", [False, True])
    async def test_stores_coded_failure_without_the_path(
        self, db_session: AsyncSession, test_user, tmp_path, foreign_image_exists
    ):
        store = FileSystemStorage(tmp_path)
        image_key = f"{test_user.id}/gone.jpg"
        queued_key = f"{uuid4()}/gone.jpg" if foreign_image_exists else image_key
        if foreign_image_exists:
            store.write(queued_key, b"another user's image")
        item = ClothingItem(
            user_id=test_user.id,
            type="shirt",
            image_path=image_key,
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.commit()

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch("app.workers.tagging.get_object_store", return_value=store),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "_call_with_fallback", new_callable=AsyncMock) as call,
        ):
            await tag_item_image({"job_try": 1}, str(item.id), str(tmp_path / queued_key))

        call.assert_not_awaited()
        refreshed = await _get_item(db_session, item.id)
        assert refreshed.status == ItemStatus.error
        assert refreshed.ai_raw_response == {
            "error": "Image not found",
            "error_code": "IMAGE_FILE_MISSING",
            "error_params": {},
        }

    @pytest.mark.asyncio
    async def test_legacy_queued_path_can_supply_missing_current_image(
        self, db_session: AsyncSession, test_user, tmp_path
    ):
        store = FileSystemStorage(tmp_path)
        queued_key = f"{test_user.id}/queued.jpg"
        store.write(queued_key, b"queued image")
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path=f"{test_user.id}/missing.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.commit()

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch("app.workers.tagging.get_object_store", return_value=store),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "analyze_image", new_callable=AsyncMock) as analyze,
        ):
            analyze.return_value = ClothingTags(type="shirt", primary_color="blue")
            result = await tag_item_image({"job_try": 1}, str(item.id), str(tmp_path / queued_key))

        assert result["status"] == "success"
        analyze.assert_awaited_once()
        assert analyze.await_args.args[0]() == b"queued image"


@pytest.fixture
def photo_storage(tmp_path, monkeypatch):
    store = FileSystemStorage(tmp_path)
    for name in ("front.jpg", "back.jpg", "label.jpg"):
        store.write(f"u/{name}", name.encode())
    monkeypatch.setattr("app.workers.tagging.get_object_store", lambda: store)
    return tmp_path


@pytest.fixture
def photos_sent(monkeypatch):
    seen: dict = {}

    def record(data, max_size=None):
        if max_size is None:
            seen["main"] = data
        else:
            seen["extra"].append(data)
        return "encoded"

    seen["extra"] = []
    monkeypatch.setattr(AIService, "_preprocess_image", staticmethod(record))
    monkeypatch.setattr(
        AIService,
        "_call_with_fallback",
        AsyncMock(
            side_effect=[
                ('{"type":"shirt","primary_color":"navy"}', None, None),
                ("A shirt", None, None),
            ]
        ),
    )
    return seen


class TestExtraPhotos:
    @pytest.mark.asyncio
    async def test_extra_photos_reach_the_ai_in_their_order(
        self, db_session: AsyncSession, test_user, photo_storage, photos_sent
    ):
        item = ClothingItem(
            user_id=test_user.id,
            type="shirt",
            image_path="u/front.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.flush()
        db_session.add_all(
            [
                ItemImage(item_id=item.id, image_path="u/label.jpg", position=1),
                ItemImage(item_id=item.id, image_path="u/back.jpg", position=0),
                # A file lost from storage is skipped rather than failing the analysis.
                ItemImage(item_id=item.id, image_path="u/gone.jpg", position=2),
            ]
        )
        await db_session.commit()

        photos = photo_storage / "u"
        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            await tag_item_image({"job_try": 1}, str(item.id), str(photos / "front.jpg"))

        assert photos_sent == {
            "main": b"front.jpg",
            "extra": [b"back.jpg", b"label.jpg"],
        }
        refreshed = await _get_item(db_session, item.id)
        assert refreshed.primary_color == "navy"

    @pytest.mark.asyncio
    async def test_choosing_another_main_photo_mid_read_never_sends_a_photo_twice(
        self, db_session: AsyncSession, session_maker, test_user, photo_storage, photos_sent
    ):
        item = ClothingItem(
            user_id=test_user.id,
            type="shirt",
            image_path="u/front.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.flush()
        extra = ItemImage(item_id=item.id, image_path="u/back.jpg", position=0)
        db_session.add(extra)
        await db_session.commit()

        read = db_session.execute
        swapped = False

        async def read_then_swap(*args, **kwargs):
            nonlocal swapped
            result = await read(*args, **kwargs)
            if not swapped:
                swapped = True
                async with session_maker() as other:
                    await other.execute(
                        update(ClothingItem)
                        .where(ClothingItem.id == item.id)
                        .values(image_path="u/back.jpg")
                    )
                    await other.execute(
                        update(ItemImage)
                        .where(ItemImage.id == extra.id)
                        .values(image_path="u/front.jpg")
                    )
                    await other.commit()
            return result

        photos = photo_storage / "u"
        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(db_session, "execute", read_then_swap),
        ):
            await tag_item_image({"job_try": 1}, str(item.id), str(photos / "front.jpg"))

        assert swapped
        assert photos_sent == {"main": b"front.jpg", "extra": [b"back.jpg"]}
