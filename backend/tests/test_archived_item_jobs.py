from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from arq.jobs import JobStatus
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.item import ClothingItem, ItemStatus, ProcessingKind
from app.models.user import User
from app.services.image_service import ImageService
from app.workers import tagging
from app.workers import worker as worker_module
from app.workers.worker import recover_stale_processing_items
from tests.image_helpers import stored_image_file


def _jpeg_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (400, 600), (10, 200, 30)).save(buf, format="JPEG")
    return buf.getvalue()


async def _make_item(db_session: AsyncSession, user: User, **overrides) -> ClothingItem:
    paths = await ImageService().process_and_store(
        user_id=user.id, image_data=_jpeg_bytes(), original_filename="test.jpg"
    )
    defaults = {
        "user_id": user.id,
        "type": "shirt",
        "image_path": paths["image_path"],
        "medium_path": paths["medium_path"],
        "thumbnail_path": paths["thumbnail_path"],
        "image_hash": paths["image_hash"],
        "status": ItemStatus.ready,
    }
    defaults.update(overrides)
    item = ClothingItem(**defaults)
    db_session.add(item)
    await db_session.commit()
    await db_session.refresh(item)
    return item


async def _archived(db_session: AsyncSession, user: User, **overrides) -> ClothingItem:
    fields = {"status": ItemStatus.archived, "is_archived": True}
    fields.update(overrides)
    return await _make_item(db_session, user, **fields)


async def _get_item(db_session: AsyncSession, item_id) -> ClothingItem:
    db_session.expire_all()
    result = await db_session.execute(select(ClothingItem).where(ClothingItem.id == item_id))
    return result.scalar_one()


def _redis() -> AsyncMock:
    redis = AsyncMock()
    redis.enqueue_job.side_effect = lambda *args, **kwargs: MagicMock(
        job_id=kwargs.get("_job_id") or "job-new"
    )
    return redis


class _NotFoundJob:
    def __init__(self, job_id, redis, _queue_name=None):
        self.job_id = job_id

    async def status(self):
        return JobStatus.not_found

    async def abort(self, timeout=None):
        return True


class TestArchiveClearsJobState:
    @pytest.mark.asyncio
    async def test_archiving_an_item_mid_job_clears_its_job_state(
        self, client: AsyncClient, test_user, auth_headers, db_session: AsyncSession
    ):
        item = await _make_item(
            db_session,
            test_user,
            status=ItemStatus.processing,
            processing_kind=ProcessingKind.rotate,
            ai_job_id="job-running",
            ai_started_at=datetime.now(UTC),
        )
        item_id = item.id

        response = await client.post(
            f"/api/v1/items/{item_id}/archive", json={}, headers=auth_headers
        )

        assert response.status_code == 200
        archived = await _get_item(db_session, item_id)
        assert archived.status == ItemStatus.archived
        assert archived.processing_kind is None
        assert archived.ai_job_id is None
        assert archived.ai_started_at is None


class TestDirectRequestsRefuseArchivedItems:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("vision_enabled", [True, False], ids=["vision on", "vision off"])
    async def test_analyze_is_refused(
        self,
        client: AsyncClient,
        test_user,
        auth_headers,
        db_session: AsyncSession,
        vision_enabled,
    ):
        item = await _archived(db_session, test_user)
        item_id = item.id
        redis = _redis()

        with (
            patch.object(get_settings(), "ai_vision_enabled", vision_enabled),
            patch("app.api.items.create_pool", AsyncMock(return_value=redis)),
        ):
            response = await client.post(f"/api/v1/items/{item_id}/analyze", headers=auth_headers)

        assert response.status_code == 409
        assert response.json()["error_code"] == "ITEM_ARCHIVED"
        redis.enqueue_job.assert_not_called()
        assert (await _get_item(db_session, item_id)).status == ItemStatus.archived

    @pytest.mark.asyncio
    async def test_cancel_analysis_is_refused(
        self, client: AsyncClient, test_user, auth_headers, db_session: AsyncSession
    ):
        item = await _archived(db_session, test_user, status=ItemStatus.processing)
        item_id = item.id

        response = await client.post(
            f"/api/v1/items/{item_id}/cancel-analysis", headers=auth_headers
        )

        assert response.status_code == 409
        assert response.json()["error_code"] == "ITEM_ARCHIVED"

    @pytest.mark.asyncio
    async def test_retag_is_refused_and_the_item_stays_archived(
        self, client: AsyncClient, test_user, auth_headers, db_session: AsyncSession
    ):
        item = await _archived(db_session, test_user)
        item_id = item.id

        response = await client.post(f"/api/v1/items/{item_id}/retag", headers=auth_headers)

        assert response.status_code == 409
        assert response.json()["error_code"] == "ITEM_ARCHIVED"
        assert (await _get_item(db_session, item_id)).status == ItemStatus.archived

    @pytest.mark.asyncio
    async def test_rotate_is_refused_and_the_photo_kept(
        self, client: AsyncClient, test_user, auth_headers, db_session: AsyncSession
    ):
        item = await _archived(db_session, test_user)
        item_id = item.id
        photo = stored_image_file(item.image_path)
        before = photo.read_bytes()

        response = await client.post(f"/api/v1/items/{item_id}/rotate", headers=auth_headers)

        assert response.status_code == 409
        assert response.json()["error_code"] == "ITEM_ARCHIVED"
        assert photo.read_bytes() == before

    @pytest.mark.asyncio
    async def test_restore_original_is_refused(
        self, client: AsyncClient, test_user, auth_headers, db_session: AsyncSession
    ):
        item = await _archived(db_session, test_user)
        item.original_image_path = item.image_path
        await db_session.commit()
        item_id = item.id

        response = await client.post(
            f"/api/v1/items/{item_id}/restore-original", headers=auth_headers
        )

        assert response.status_code == 409
        assert response.json()["error_code"] == "ITEM_ARCHIVED"
        assert (await _get_item(db_session, item_id)).original_image_path is not None


class TestBulkActionsSkipArchivedItems:
    @pytest.mark.asyncio
    async def test_bulk_analyze_skips_archived_items(
        self, client: AsyncClient, test_user, auth_headers, db_session: AsyncSession
    ):
        archived = await _archived(db_session, test_user)
        live = await _make_item(db_session, test_user)
        archived_id, live_id = archived.id, live.id
        redis = _redis()

        with (
            patch.object(get_settings(), "ai_vision_enabled", True),
            patch("app.api.items.create_pool", AsyncMock(return_value=redis)),
        ):
            response = await client.post(
                "/api/v1/items/bulk/analyze",
                json={"item_ids": [str(archived_id), str(live_id)]},
                headers=auth_headers,
            )

        assert response.status_code == 200
        body = response.json()
        assert body["queued"] == 1
        assert body["skipped"] == 1
        queued_ids = [call.args[1] for call in redis.enqueue_job.call_args_list]
        assert queued_ids == [str(live_id)]
        kept = await _get_item(db_session, archived_id)
        assert kept.status == ItemStatus.archived
        assert kept.ai_job_id is None

    @pytest.mark.asyncio
    async def test_bulk_analyze_with_vision_off_leaves_archived_items_archived(
        self, client: AsyncClient, test_user, auth_headers, db_session: AsyncSession
    ):
        archived = await _archived(db_session, test_user)
        archived_id = archived.id

        with patch.object(get_settings(), "ai_vision_enabled", False):
            response = await client.post(
                "/api/v1/items/bulk/analyze",
                json={"item_ids": [str(archived_id)]},
                headers=auth_headers,
            )

        assert response.status_code == 200
        assert (await _get_item(db_session, archived_id)).status == ItemStatus.archived

    @pytest.mark.asyncio
    async def test_bulk_cancel_skips_archived_items(
        self, client: AsyncClient, test_user, auth_headers, db_session: AsyncSession
    ):
        archived = await _archived(
            db_session, test_user, status=ItemStatus.processing, ai_job_id="job-archived"
        )
        archived_id = archived.id

        with (
            patch("app.api.items.create_pool", AsyncMock(return_value=_redis())),
            patch("app.api.items.Job", _NotFoundJob),
        ):
            response = await client.post(
                "/api/v1/items/bulk/cancel-analysis",
                json={"item_ids": [str(archived_id)]},
                headers=auth_headers,
            )

        assert response.status_code == 200
        body = response.json()
        assert body["cancelled"] == 0
        assert body["skipped"] == 1
        assert (await _get_item(db_session, archived_id)).status == ItemStatus.processing

    @pytest.mark.asyncio
    @pytest.mark.parametrize("endpoint", ["rotate", "remove-background"])
    async def test_bulk_image_jobs_skip_archived_items(
        self, client: AsyncClient, test_user, auth_headers, db_session: AsyncSession, endpoint
    ):
        archived = await _archived(db_session, test_user)
        archived_id = archived.id
        redis = _redis()

        with patch("app.api.items.create_pool", AsyncMock(return_value=redis)):
            response = await client.post(
                f"/api/v1/items/bulk/{endpoint}",
                json={"item_ids": [str(archived_id)]},
                headers=auth_headers,
            )

        assert response.status_code == 200
        assert response.json()["skipped"] == 1
        redis.enqueue_job.assert_not_called()
        assert (await _get_item(db_session, archived_id)).status == ItemStatus.archived


class TestWorkerPathsKeepArchivedItemsArchived:
    @pytest.mark.asyncio
    async def test_the_stale_sweep_settles_an_archived_item_as_archived(
        self, db_session: AsyncSession, test_user, monkeypatch
    ):
        monkeypatch.setattr(worker_module, "Job", _NotFoundJob)
        item = await _archived(
            db_session,
            test_user,
            status=ItemStatus.processing,
            ai_job_id="job-lost",
            ai_started_at=datetime.now(UTC) - timedelta(days=1),
        )
        item_id = item.id

        with (
            patch("app.workers.worker.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            await recover_stale_processing_items({"redis": object()})

        swept = await _get_item(db_session, item_id)
        assert swept.status == ItemStatus.archived
        assert swept.ai_job_id is None
        assert swept.ai_started_at is None
        assert swept.ai_failed_at is None

    @pytest.mark.asyncio
    async def test_a_failed_analysis_leaves_an_archived_item_archived(
        self, db_session: AsyncSession, test_user
    ):
        item = await _archived(db_session, test_user, status=ItemStatus.processing)
        item_id = item.id

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            await tagging.update_item_status_to_error({}, str(item_id), {"error": "boom"})

        assert (await _get_item(db_session, item_id)).status == ItemStatus.archived

    @pytest.mark.asyncio
    async def test_a_skipped_analysis_leaves_an_archived_item_archived(
        self, db_session: AsyncSession, test_user
    ):
        item = await _archived(db_session, test_user, status=ItemStatus.processing)
        item_id = item.id

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            await tagging.mark_item_tagging_skipped({}, str(item_id))

        assert (await _get_item(db_session, item_id)).status == ItemStatus.archived
