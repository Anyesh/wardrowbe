import asyncio
from datetime import UTC, datetime, timedelta
from io import BytesIO
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import pytest
from arq import Retry
from httpx import AsyncClient
from PIL import Image, ImageDraw
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus
from app.services.ai_service import AIResponseTruncatedError, AIService, ClothingTags
from app.workers import tagging as tagging_module
from app.workers.tagging import tag_item_image
from app.workers.worker import WorkerSettings, stale_processing_cutoff_seconds


def _image_bytes(i: int = 0) -> bytes:
    # phash keys off low-frequency DCT structure, so noise and fine detail all
    # collapse to one hash. Encode the index as a coarse block grid instead so
    # each generated image gets a distinct hash and clears duplicate detection.
    img = Image.new("RGB", (128, 128), (15, 15, 20))
    d = ImageDraw.Draw(img)
    for bit in range(16):
        if (i >> bit) & 1:
            cx, cy = (bit % 4) * 32, (bit // 4) * 32
            d.rectangle([cx, cy, cx + 30, cy + 30], fill=(235, 235, 240))
    buf = BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


class _OrderRecorder:
    def __init__(self):
        self.events: list[str] = []

    def redis(self):
        async def enqueue_job(*args, **kwargs):
            self.events.append("enqueue")
            job = AsyncMock()
            job.job_id = str(uuid4())
            return job

        pool = AsyncMock()
        pool.enqueue_job.side_effect = enqueue_job
        return pool


def _patch_commit(recorder: _OrderRecorder):
    original = AsyncSession.commit

    async def recording_commit(self):
        recorder.events.append("commit")
        return await original(self)

    return patch.object(AsyncSession, "commit", recording_commit)


class TestEnqueueHappensAfterCommit:
    """The worker runs in a separate process against its own connection, so a job
    enqueued before the row is committed can dequeue against an invisible row."""

    @pytest.mark.asyncio
    async def test_single_upload_commits_before_enqueue(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession
    ):
        rec = _OrderRecorder()
        with (
            patch("app.api.items.create_pool", new_callable=AsyncMock) as pool,
            _patch_commit(rec),
        ):
            pool.return_value = rec.redis()
            resp = await client.post(
                "/api/v1/items",
                files={"image": ("a.jpg", _image_bytes(1), "image/jpeg")},
                headers=auth_headers,
            )

        assert resp.status_code == 201
        assert "enqueue" in rec.events
        assert rec.events.index("commit") < rec.events.index("enqueue"), rec.events

    @pytest.mark.asyncio
    async def test_bulk_upload_commits_before_every_enqueue(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession
    ):
        rec = _OrderRecorder()
        files = [("images", (f"i{i}.jpg", _image_bytes(i + 2), "image/jpeg")) for i in range(3)]
        with (
            patch("app.api.items.create_pool", new_callable=AsyncMock) as pool,
            _patch_commit(rec),
        ):
            pool.return_value = rec.redis()
            resp = await client.post("/api/v1/items/bulk", files=files, headers=auth_headers)

        assert resp.status_code == 201
        assert resp.json()["successful"] == 3
        assert rec.events.count("enqueue") == 3
        for idx, event in enumerate(rec.events):
            if event == "enqueue":
                assert "commit" in rec.events[:idx], f"enqueue at {idx} with no prior commit"


@pytest.mark.usefixtures("stub_tagging_image_store")
class TestWorkerFailsLoudly:
    @pytest.mark.asyncio
    async def test_raises_when_item_not_visible(self, db_session: AsyncSession):
        """A missing row means the producer's transaction has not landed yet.
        Raising lets arq retry; returning would silently strand the item."""
        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "analyze_image", new_callable=AsyncMock) as analyze,
        ):
            analyze.return_value = type(
                "T", (), {"type": "top", "primary_color": "blue", "raw_response": None}
            )()
            # Surfaced as Retry so arq reschedules: arq only reschedules on
            # Retry, a plain raise would fail the job outright.
            with pytest.raises(Retry):
                await tag_item_image({"job_try": 1}, str(uuid4()), __file__)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "error",
        [RuntimeError("upstream 500"), AIResponseTruncatedError("upstream 500 cut off")],
        ids=["error", "retryable-truncation"],
    )
    async def test_reraises_ai_errors_so_arq_can_retry(
        self, db_session: AsyncSession, test_user, error
    ):
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/x.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.commit()

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "analyze_image", new_callable=AsyncMock) as analyze,
        ):
            analyze.side_effect = error
            with pytest.raises(Retry):
                await tag_item_image({"job_try": 1}, str(item.id), item.image_path)

        # Still processing: arq has retries left, so the item must not be
        # condemned until the final attempt is spent.
        await db_session.refresh(item)
        assert item.status == ItemStatus.processing

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("job_try", "error", "code"),
        [
            (WorkerSettings.max_tries, RuntimeError("upstream 500"), "AI_ANALYSIS_FAILED"),
            (
                1,
                AIResponseTruncatedError("upstream 500 cut off", retryable=False),
                "AI_RESPONSE_EMPTY",
            ),
        ],
        ids=["final-attempt", "deterministic-truncation"],
    )
    async def test_marks_error_on_final_attempt(
        self, db_session: AsyncSession, test_user, job_try, error, code
    ):
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/y.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.commit()

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "analyze_image", new_callable=AsyncMock) as analyze,
        ):
            analyze.side_effect = error
            with pytest.raises(type(error)):
                await tag_item_image({"job_try": job_try}, str(item.id), item.image_path)

        await db_session.refresh(item)
        assert item.status == ItemStatus.error
        assert "upstream 500" in item.ai_raw_response["error"]
        assert item.ai_raw_response["error_code"] == code


@pytest.mark.usefixtures("stub_tagging_image_store")
class TestAiStartedAtLifecycle:
    @pytest.mark.asyncio
    async def test_sets_ai_started_at_on_attempt(self, db_session: AsyncSession, test_user):
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/started.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.commit()

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "analyze_image", new_callable=AsyncMock) as analyze,
        ):
            analyze.return_value = ClothingTags(
                type="shirt", primary_color="blue", colors=["blue"], confidence=0.9
            )
            await tag_item_image({"job_try": 1}, str(item.id), item.image_path)

        await db_session.refresh(item)
        assert item.ai_started_at is not None

    @pytest.mark.asyncio
    async def test_clears_ai_started_at_before_non_final_retry(
        self, db_session: AsyncSession, test_user
    ):
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/retry.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.commit()

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "analyze_image", new_callable=AsyncMock) as analyze,
        ):
            analyze.side_effect = RuntimeError("upstream 500")
            with pytest.raises(Retry):
                await tag_item_image({"job_try": 1}, str(item.id), item.image_path)

        await db_session.refresh(item)
        assert item.status == ItemStatus.processing
        assert item.ai_started_at is None

    @pytest.mark.asyncio
    async def test_cancelled_error_clears_marker_not_status(
        self, db_session: AsyncSession, test_user
    ):
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/cancel.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.commit()

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "analyze_image", new_callable=AsyncMock) as analyze,
        ):
            analyze.side_effect = asyncio.CancelledError()
            with pytest.raises(asyncio.CancelledError):
                await tag_item_image({"job_try": 1}, str(item.id), item.image_path)

        await db_session.refresh(item)
        # Not `error` - cancel_item_analysis owns the terminal state for a
        # cancelled job via its own guarded update; this must not race it.
        assert item.status == ItemStatus.processing
        assert item.ai_started_at is None

    @pytest.mark.asyncio
    async def test_hung_ai_call_trips_budget_and_retries_normally(
        self, db_session: AsyncSession, test_user, monkeypatch
    ):
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/hung.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.commit()

        monkeypatch.setattr(tagging_module, "_tagging_call_budget", lambda ai_service: 0.05)
        started = False

        async def _hang(self, path, locale="en", extra_images=()):
            nonlocal started
            started = True
            await asyncio.sleep(10)

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "analyze_image", _hang),
        ):
            with pytest.raises(Retry):
                await tag_item_image({"job_try": 1}, str(item.id), item.image_path)

        assert started, "the timeout test must reach the simulated hung AI call"
        await db_session.refresh(item)
        # A budget timeout goes through the normal retry path - unlike arq's own
        # job_timeout kill, which does not retry at all.
        assert item.status == ItemStatus.processing
        assert item.ai_started_at is None


class TestStaleCutoffCannotCondemnLiveJobs:
    def test_cutoff_exceeds_job_timeout(self):
        assert stale_processing_cutoff_seconds() > WorkerSettings.job_timeout


class TestRetryBackoff:
    @pytest.mark.asyncio
    async def test_sleeps_between_failed_attempts(self):
        service = AIService()
        slept: list[float] = []

        async def fake_sleep(seconds):
            slept.append(seconds)

        class _Resp:
            status_code = 500

            def raise_for_status(self):
                raise httpx.HTTPStatusError("boom", request=None, response=self)

        with (
            patch("app.services.ai_service.asyncio.sleep", side_effect=fake_sleep),
            patch("httpx.AsyncClient.post", new_callable=AsyncMock) as post,
        ):
            post.return_value = _Resp()
            content, err, _ = await service._call_with_fallback([], "tags")

        assert content is None
        assert err is not None
        assert slept, "expected backoff between retries, got none"
        assert slept == sorted(slept), f"backoff should not shrink: {slept}"


class TestFailureReasonReachesTheApi:
    @pytest.mark.asyncio
    async def test_error_reason_exposed_on_item_response(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/z.jpg",
            status=ItemStatus.error,
            ai_raw_response={"error": "AI endpoint returned 404"},
        )
        db_session.add(item)
        await db_session.commit()

        resp = await client.get(f"/api/v1/items/{item.id}", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["ai_error"] == "AI endpoint returned 404"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("raw", "error", "code", "params"),
        [
            (
                {
                    "error": "cut off",
                    "error_code": "AI_RESPONSE_EMPTY",
                    "error_params": {"max_tokens": 4096},
                },
                "cut off",
                "AI_RESPONSE_EMPTY",
                {"max_tokens": 4096},
            ),
            (
                {"error": "", "error_code": "ANALYSIS_TIMED_OUT", "error_params": {}},
                None,
                "ANALYSIS_TIMED_OUT",
                {},
            ),
            ({"error": "boom"}, "boom", None, None),
        ],
        ids=["coded", "coded-without-text", "legacy"],
    )
    async def test_failure_code_exposed_on_item_and_queue(
        self,
        client: AsyncClient,
        auth_headers,
        db_session: AsyncSession,
        test_user,
        raw,
        error,
        code,
        params,
    ):
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/coded.jpg",
            status=ItemStatus.error,
            ai_failed_at=datetime.now(UTC),
            ai_raw_response=raw,
        )
        db_session.add(item)
        await db_session.commit()

        body = (await client.get(f"/api/v1/items/{item.id}", headers=auth_headers)).json()
        progress = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()

        assert (body["ai_error"], body["ai_error_code"], body["ai_error_params"]) == (
            error,
            code,
            params,
        )
        [failure] = progress["failures"]
        assert (failure["error"], failure["error_code"], failure["error_params"]) == (
            error,
            code,
            params,
        )

    @pytest.mark.asyncio
    async def test_unrecognized_type_exposed_on_item_response(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        fields = tagging_module.tags_to_item_fields(
            ClothingTags(unrecognized_type="culottes"), '{"type": "culottes"}'
        )
        assert fields["ai_raw_response"] == {
            "raw_text": '{"type": "culottes"}',
            "unrecognized_type": "culottes",
        }
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/u.jpg",
            ai_raw_response=fields["ai_raw_response"],
        )
        db_session.add(item)
        await db_session.commit()

        resp = await client.get(f"/api/v1/items/{item.id}", headers=auth_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["ai_unrecognized_type"] == "culottes"
        assert body["ai_error"] is None

    @pytest.mark.asyncio
    async def test_processing_kind_exposed_on_item_response(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        # The frontend needs this to tell a background-removal failure apart
        # from a generic AI-tagging failure and label/retry it correctly.
        item = ClothingItem(
            user_id=test_user.id,
            type="shirt",
            image_path="t/bg.jpg",
            status=ItemStatus.error,
            processing_kind="background_removal",
        )
        db_session.add(item)
        await db_session.commit()

        resp = await client.get(f"/api/v1/items/{item.id}", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["processing_kind"] == "background_removal"


class TestTaggingQueueProgress:
    @pytest.mark.asyncio
    async def test_reports_counts_across_whole_wardrobe(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        for i in range(3):
            db_session.add(
                ClothingItem(
                    user_id=test_user.id,
                    type="unknown",
                    image_path=f"t/p{i}.jpg",
                    status=ItemStatus.processing,
                )
            )
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="shirt",
                image_path="t/r.jpg",
                status=ItemStatus.ready,
            )
        )
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="shirt",
                image_path="t/e.jpg",
                status=ItemStatus.error,
            )
        )
        await db_session.commit()

        resp = await client.get("/api/v1/items/tagging-progress", headers=auth_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["processing"] == 3
        assert body["failed"] == 1
        assert body["total"] == 5
        assert body["completed"] == 1
        # None of the processing items ever started, so they're all queued.
        assert body["queued"] == 3
        assert body["analyzing"] == 0

    @pytest.mark.asyncio
    async def test_splits_queued_from_analyzing(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="unknown",
                image_path="t/queued.jpg",
                status=ItemStatus.processing,
            )
        )
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="unknown",
                image_path="t/analyzing.jpg",
                status=ItemStatus.processing,
                ai_started_at=datetime.now(UTC),
            )
        )
        await db_session.commit()

        resp = await client.get("/api/v1/items/tagging-progress", headers=auth_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["processing"] == 2
        assert body["queued"] == 1
        assert body["analyzing"] == 1

    @pytest.mark.asyncio
    async def test_excludes_background_removal_jobs(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        # A queued background-removal job reuses status=processing with a NULL
        # ai_started_at - exactly the shape of a queued tagging job - so without
        # the processing_kind exclusion it would inflate this banner's counts.
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="shirt",
                image_path="t/bg.jpg",
                status=ItemStatus.processing,
                processing_kind="background_removal",
            )
        )
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="shirt",
                image_path="t/tagging.jpg",
                status=ItemStatus.processing,
            )
        )
        await db_session.commit()

        resp = await client.get("/api/v1/items/tagging-progress", headers=auth_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["processing"] == 1
        assert body["queued"] == 1
        assert body["analyzing"] == 0
        assert body["total"] == 1


class TestTaggingConcurrencySetting:
    def test_ai_tagging_concurrency_setting_is_respected(self):
        from app.config import Settings

        assert Settings(ai_tagging_concurrency=2).ai_tagging_concurrency == 2

    def test_ai_tagging_concurrency_requires_at_least_one(self):
        from pydantic import ValidationError

        from app.config import Settings

        with pytest.raises(ValidationError):
            Settings(ai_tagging_concurrency=0)

    def test_worker_max_jobs_matches_setting(self):
        from app.config import get_settings

        # Regression guard against the concurrency ceiling silently reverting to
        # a hardcoded literal - both sides read the same cached settings at
        # import time, so this isn't a behavioral proof, just a tripwire.
        assert WorkerSettings.max_jobs == get_settings().ai_tagging_concurrency

    def test_ai_tagging_concurrency_defaults_to_one(self, monkeypatch):
        from app.config import Settings

        monkeypatch.delenv("AI_TAGGING_CONCURRENCY", raising=False)

        # One at a time is the only default that holds for the self-hosted
        # target (a single local Ollama serving requests serially): with N in
        # flight each request's observed latency is N times the model's own
        # time, and AI_TIMEOUT is exceeded long before the model is actually
        # slow. Hosted/GPU backends raise this explicitly.
        assert Settings(_env_file=None).ai_tagging_concurrency == 1

    @pytest.mark.asyncio
    async def test_ai_service_does_not_throttle_in_process(self):
        # The arq pool (max_jobs) is the concurrency bound, on purpose: a job
        # waiting in Redis costs nothing, while a job parked on an in-process
        # semaphore keeps burning _tagging_call_budget and arq's job_timeout
        # and so re-creates the #154 timeout cascade for slow local models.
        # AIService therefore must not add its own gate.
        service = AIService()
        in_flight = 0
        max_in_flight = 0

        class _OkResponse:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"choices": [{"message": {"content": "{}"}}]}

        async def fake_post(*args, **kwargs):
            nonlocal in_flight, max_in_flight
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
            await asyncio.sleep(0.05)
            in_flight -= 1
            return _OkResponse()

        with patch("httpx.AsyncClient.post", side_effect=fake_post):
            await asyncio.gather(*[service._call_with_fallback([], "tags") for _ in range(3)])

        assert max_in_flight == 3


@pytest.mark.usefixtures("stub_tagging_image_store")
class TestAnalysisDuration:
    @pytest.mark.asyncio
    async def test_records_completion_time_on_success(self, db_session: AsyncSession, test_user):
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/done.jpg",
            status=ItemStatus.processing,
        )
        db_session.add(item)
        await db_session.commit()

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "analyze_image", new_callable=AsyncMock) as analyze,
        ):
            analyze.return_value = ClothingTags(
                type="shirt", primary_color="blue", colors=["blue"], confidence=0.9
            )
            await tag_item_image({"job_try": 1}, str(item.id), item.image_path)

        await db_session.refresh(item)
        assert item.ai_completed_at is not None
        assert item.ai_started_at is not None
        assert item.ai_completed_at >= item.ai_started_at

    @pytest.mark.asyncio
    async def test_new_attempt_clears_previous_completion_time(
        self, db_session: AsyncSession, test_user
    ):
        # Both timestamps are per-attempt. Leaving the previous run's completion
        # behind would make a re-analysis report a duration measured against an
        # older start, so the panel would show a negative or absurd figure while
        # the item is still analyzing.
        item = ClothingItem(
            user_id=test_user.id,
            type="unknown",
            image_path="t/redo.jpg",
            status=ItemStatus.processing,
            ai_started_at=datetime(2026, 1, 1, tzinfo=UTC),
            ai_completed_at=datetime(2026, 1, 1, 0, 5, tzinfo=UTC),
        )
        db_session.add(item)
        await db_session.commit()

        with (
            patch("app.workers.tagging.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(AIService, "analyze_image", new_callable=AsyncMock) as analyze,
        ):
            analyze.side_effect = RuntimeError("upstream 500")
            with pytest.raises(Retry):
                await tag_item_image({"job_try": 1}, str(item.id), item.image_path)

        await db_session.refresh(item)
        assert item.ai_completed_at is None


def _ready(user_id, name: str, completed_at, started_at=None) -> ClothingItem:
    return ClothingItem(
        user_id=user_id,
        type="shirt",
        name=name,
        image_path=f"t/{name}.jpg",
        status=ItemStatus.ready,
        ai_processed=True,
        ai_started_at=started_at,
        ai_completed_at=completed_at,
    )


class TestBatchProgress:
    @pytest.mark.asyncio
    async def test_batch_counts_the_import_not_the_wardrobe(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        # The reporter's case: 3 new items imported into a wardrobe that already
        # holds 6 analyzed ones. Wardrobe-wide the run opens at 67% done and
        # creeps; batch-wide it opens at 0 of 3.
        long_ago = datetime.now(UTC) - timedelta(days=30)
        for i in range(6):
            db_session.add(_ready(test_user.id, f"old{i}", long_ago))
        for i in range(3):
            db_session.add(
                ClothingItem(
                    user_id=test_user.id,
                    type="unknown",
                    image_path=f"t/new{i}.jpg",
                    status=ItemStatus.processing,
                )
            )
        await db_session.commit()

        resp = await client.get("/api/v1/items/tagging-progress", headers=auth_headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 9
        assert body["batch_total"] == 3
        assert body["batch_completed"] == 0
        assert body["batch_failed"] == 0

    @pytest.mark.asyncio
    async def test_batch_completion_advances_as_items_finish(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        long_ago = datetime.now(UTC) - timedelta(days=30)
        db_session.add(_ready(test_user.id, "old", long_ago))
        started = datetime.now(UTC) - timedelta(seconds=40)
        db_session.add(_ready(test_user.id, "justdone", datetime.now(UTC), started_at=started))
        for i in range(2):
            db_session.add(
                ClothingItem(
                    user_id=test_user.id,
                    type="unknown",
                    image_path=f"t/pending{i}.jpg",
                    status=ItemStatus.processing,
                )
            )
        await db_session.commit()

        body = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()
        assert body["batch_completed"] == 1
        assert body["batch_total"] == 3
        assert body["recent"][0]["name"] == "justdone"
        assert body["recent"][0]["duration_seconds"] == pytest.approx(40, abs=2)
        assert body["avg_duration_seconds"] == pytest.approx(40, abs=2)
        # Two still queued, one at a time, at roughly 40s each.
        assert body["eta_seconds"] == pytest.approx(80, abs=5)

    @pytest.mark.asyncio
    async def test_batch_grows_when_more_items_arrive_mid_run(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        for i in range(2):
            db_session.add(
                ClothingItem(
                    user_id=test_user.id,
                    type="unknown",
                    image_path=f"t/first{i}.jpg",
                    status=ItemStatus.processing,
                )
            )
        await db_session.commit()
        first = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()
        assert first["batch_total"] == 2

        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="unknown",
                image_path="t/second.jpg",
                status=ItemStatus.processing,
            )
        )
        await db_session.commit()

        second = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()
        assert second["batch_total"] == 3

    @pytest.mark.asyncio
    async def test_empty_wardrobe_reports_no_batch(
        self, client: AsyncClient, auth_headers, test_user
    ):
        body = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()
        assert body["batch_total"] == 0
        assert body["batch_completed"] == 0
        assert body["current"] == []
        assert body["recent"] == []
        assert body["failures"] == []
        assert body["avg_duration_seconds"] is None
        assert body["eta_seconds"] is None

    @pytest.mark.asyncio
    async def test_queued_batch_has_no_average_and_no_eta(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        for i in range(3):
            db_session.add(
                ClothingItem(
                    user_id=test_user.id,
                    type="unknown",
                    image_path=f"t/q{i}.jpg",
                    status=ItemStatus.processing,
                )
            )
        await db_session.commit()

        body = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()
        assert body["batch_total"] == 3
        assert body["avg_duration_seconds"] is None
        assert body["eta_seconds"] is None

    @pytest.mark.asyncio
    async def test_all_failed_batch_reports_reasons(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        now = datetime.now(UTC)
        for i in range(2):
            db_session.add(
                ClothingItem(
                    user_id=test_user.id,
                    type="unknown",
                    name=f"broken{i}",
                    image_path=f"t/f{i}.jpg",
                    status=ItemStatus.error,
                    ai_failed_at=now,
                    ai_raw_response={"error": "connection refused"},
                )
            )
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="unknown",
                image_path="t/live.jpg",
                status=ItemStatus.processing,
            )
        )
        await db_session.commit()

        body = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()
        assert body["failed"] == 2
        assert body["batch_failed"] == 2
        assert body["batch_total"] == 3
        assert {f["error"] for f in body["failures"]} == {"connection refused"}

    @pytest.mark.asyncio
    async def test_background_removal_stays_out_of_the_batch(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="shirt",
                image_path="t/bg.jpg",
                status=ItemStatus.processing,
                processing_kind="background_removal",
            )
        )
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="shirt",
                image_path="t/bgfail.jpg",
                status=ItemStatus.error,
                processing_kind="background_removal",
                ai_failed_at=datetime.now(UTC),
                ai_raw_response={"error": "rembg unreachable"},
            )
        )
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="unknown",
                image_path="t/tag.jpg",
                status=ItemStatus.processing,
            )
        )
        await db_session.commit()

        body = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()
        assert body["batch_total"] == 1
        assert body["batch_failed"] == 0
        assert body["failures"] == []

    @pytest.mark.asyncio
    async def test_currently_analyzing_items_are_listed(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        started = datetime.now(UTC) - timedelta(seconds=12)
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="unknown",
                name="inflight",
                image_path="t/inflight.jpg",
                thumbnail_path="t/inflight_thumb.jpg",
                status=ItemStatus.processing,
                ai_started_at=started,
            )
        )
        db_session.add(
            ClothingItem(
                user_id=test_user.id,
                type="unknown",
                image_path="t/waiting.jpg",
                status=ItemStatus.processing,
            )
        )
        await db_session.commit()

        body = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()
        assert len(body["current"]) == 1
        assert body["current"][0]["name"] == "inflight"
        assert body["current"][0]["started_at"] is not None
        assert body["current"][0]["image_url"] is not None

    @pytest.mark.asyncio
    async def test_reports_configured_concurrency(
        self, client: AsyncClient, auth_headers, monkeypatch
    ):
        body = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()
        from app.config import get_settings

        assert body["concurrency"] == get_settings().ai_tagging_concurrency

    @pytest.mark.asyncio
    async def test_reanalysis_of_an_old_item_does_not_claim_the_wardrobe(
        self, client: AsyncClient, auth_headers, db_session: AsyncSession, test_user
    ):
        # A re-analysis anchors on when the attempt started, not on the item's
        # creation date, or every item analyzed since that old item was uploaded
        # would be counted into this "batch".
        long_ago = datetime.now(UTC) - timedelta(days=30)
        for i in range(5):
            db_session.add(_ready(test_user.id, f"since{i}", datetime.now(UTC) - timedelta(days=1)))
        old = ClothingItem(
            user_id=test_user.id,
            type="shirt",
            name="revisited",
            image_path="t/revisited.jpg",
            status=ItemStatus.processing,
            ai_processed=True,
            ai_started_at=datetime.now(UTC),
        )
        db_session.add(old)
        await db_session.commit()
        await db_session.execute(
            update(ClothingItem).where(ClothingItem.id == old.id).values(created_at=long_ago)
        )
        await db_session.commit()

        body = (await client.get("/api/v1/items/tagging-progress", headers=auth_headers)).json()
        assert body["batch_total"] == 1
        assert body["batch_completed"] == 0
