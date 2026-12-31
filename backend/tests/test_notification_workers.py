"""Tests for notification worker concurrency fixes."""

import uuid
from contextlib import ExitStack
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import pytest_asyncio
from arq import Retry
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.models.item import ClothingItem
from app.models.notification import Notification, NotificationSettings, NotificationStatus
from app.models.outfit import Outfit, OutfitSource, OutfitStatus
from app.models.schedule import Schedule
from app.models.user import User
from app.services.calendar_service import CalendarError
from app.services.notification_providers import EXPO_PUSH_URL
from app.services.notification_service import NotificationDispatcher
from app.services.recommendation_service import AIRecommendationError, InsufficientWardrobeError
from app.utils import redis_lock
from app.utils.errors import CodedValueError
from app.workers.notifications import (
    _check_wash_reminders_inner,
    check_scheduled_notifications,
    process_scheduled_notification,
    retry_failed_notifications,
    wash_reminder_message,
)
from app.workers.worker import WorkerSettings


@pytest_asyncio.fixture(autouse=True)
async def clean_schedules(db_session: AsyncSession):
    await db_session.execute(delete(Schedule))
    await db_session.commit()


@pytest_asyncio.fixture
async def schedule_user(db_session: AsyncSession) -> User:
    unique_id = uuid.uuid4()
    user = User(
        id=unique_id,
        external_id=f"sched-user-{unique_id}",
        email=f"sched-{unique_id}@example.com",
        display_name="Schedule User",
        timezone="UTC",
        is_active=True,
        onboarding_completed=True,
        location_lat=Decimal("40.71427800"),
        location_lon=Decimal("-74.00597200"),
        location_name="New York",
    )
    db_session.add(user)
    await db_session.commit()
    await db_session.refresh(user)
    return user


@pytest_asyncio.fixture
async def ntfy_channel(db_session: AsyncSession, schedule_user: User) -> NotificationSettings:
    channel = NotificationSettings(
        user_id=schedule_user.id,
        channel="ntfy",
        enabled=True,
        config={"server": "https://ntfy.sh", "topic": "test-topic"},
    )
    db_session.add(channel)
    await db_session.commit()
    await db_session.refresh(channel)
    return channel


def _make_due_schedule(
    user: User,
    *,
    offset_minutes: int = 0,
    last_triggered_at: datetime | None = None,
    notify_day_before: bool = False,
) -> Schedule:
    now = datetime.now(UTC)
    target = now + timedelta(minutes=offset_minutes)
    day = now.weekday() if not notify_day_before else (now.weekday() + 1) % 7
    return Schedule(
        id=uuid.uuid4(),
        user_id=user.id,
        day_of_week=day,
        notification_time=time(target.hour, target.minute),
        occasion="casual",
        enabled=True,
        notify_day_before=notify_day_before,
        last_triggered_at=last_triggered_at,
    )


# ── check_scheduled_notifications ──


class TestCheckScheduledNotifications:
    @pytest.mark.asyncio
    async def test_due_schedule_gets_marked_and_enqueued(
        self, db_session: AsyncSession, schedule_user: User
    ):
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()

        enqueue_mock = AsyncMock()
        ctx = {"redis": MagicMock(enqueue_job=enqueue_mock)}

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await check_scheduled_notifications(ctx)

        assert result["enqueued"] == 1
        enqueue_mock.assert_called_once()
        call_args = enqueue_mock.call_args
        assert call_args.args == ("process_scheduled_notification", str(schedule.id))
        assert call_args.kwargs["_queue_name"] == "arq:tagging"
        assert call_args.kwargs["_job_id"].startswith(f"sched:{schedule.id}:")
        await db_session.refresh(schedule)
        assert schedule.last_triggered_at is not None

    @pytest.mark.asyncio
    async def test_bad_stored_timezone_matches_schedule_as_utc(
        self, db_session: AsyncSession, schedule_user: User
    ):
        schedule_user.timezone = "Mars/Olympus_Mons"
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()

        ctx = {"redis": MagicMock(enqueue_job=AsyncMock())}

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await check_scheduled_notifications(ctx)

        assert result["enqueued"] == 1

    @pytest.mark.asyncio
    async def test_recently_triggered_schedule_is_skipped(
        self, db_session: AsyncSession, schedule_user: User
    ):
        schedule = _make_due_schedule(
            schedule_user,
            last_triggered_at=datetime.now(UTC) - timedelta(minutes=10),
        )
        db_session.add(schedule)
        await db_session.commit()

        ctx = {"redis": MagicMock(enqueue_job=AsyncMock())}

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await check_scheduled_notifications(ctx)

        assert result["enqueued"] == 0

    @pytest.mark.asyncio
    async def test_schedule_outside_time_window_is_skipped(
        self, db_session: AsyncSession, schedule_user: User
    ):
        schedule = _make_due_schedule(schedule_user, offset_minutes=30)
        db_session.add(schedule)
        await db_session.commit()

        ctx = {"redis": MagicMock(enqueue_job=AsyncMock())}

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await check_scheduled_notifications(ctx)

        assert result["enqueued"] == 0

    @pytest.mark.asyncio
    async def test_multiple_due_schedules_all_committed_before_enqueue(
        self, db_session: AsyncSession, schedule_user: User
    ):
        s1 = _make_due_schedule(schedule_user)
        s2 = _make_due_schedule(schedule_user)
        s2.occasion = "work"
        db_session.add_all([s1, s2])
        await db_session.commit()

        call_order: list[str] = []
        original_commit = db_session.commit

        async def tracking_commit():
            call_order.append("commit")
            await original_commit()

        enqueue_mock = AsyncMock(side_effect=lambda *a, **kw: call_order.append("enqueue"))
        ctx = {"redis": MagicMock(enqueue_job=enqueue_mock)}

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(db_session, "commit", side_effect=tracking_commit),
        ):
            result = await check_scheduled_notifications(ctx)

        assert result["enqueued"] == 2
        # commit happens before any enqueue
        assert call_order.index("commit") < call_order.index("enqueue")

    @pytest.mark.asyncio
    async def test_enqueue_failure_does_not_rollback_last_triggered_at(
        self, db_session: AsyncSession, schedule_user: User
    ):
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()

        enqueue_mock = AsyncMock(side_effect=ConnectionError("redis down"))
        ctx = {"redis": MagicMock(enqueue_job=enqueue_mock)}

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await check_scheduled_notifications(ctx)

        # Schedule was still marked even though enqueue failed
        assert result["enqueued"] == 1
        await db_session.refresh(schedule)
        assert schedule.last_triggered_at is not None


# ── process_scheduled_notification ──


class TestProcessScheduledNotification:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("notify_day_before", "lat", "lon"),
        [
            pytest.param(False, "40.71427800", "-74.00597200", id="today"),
            pytest.param(True, "40.71427800", "-74.00597200", id="day-before"),
            pytest.param(True, "0", "37.00000000", id="day-before-on-the-equator"),
            pytest.param(True, "51.50000000", "0", id="day-before-on-greenwich"),
        ],
    )
    async def test_happy_path_generates_outfit_and_sends(
        self,
        db_session: AsyncSession,
        schedule_user: User,
        ntfy_channel,
        notify_day_before,
        lat,
        lon,
    ):
        schedule_user.location_lat = Decimal(lat)
        schedule_user.location_lon = Decimal(lon)
        schedule = _make_due_schedule(schedule_user, notify_day_before=notify_day_before)
        outfit = Outfit(
            user_id=schedule_user.id,
            occasion="casual",
            scheduled_for=datetime.now(UTC).date(),
            status=OutfitStatus.pending,
            source=OutfitSource.scheduled,
            reasoning="Light layers",
        )
        db_session.add_all([schedule, outfit])
        await db_session.commit()

        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(return_value=outfit)
        post = _fake_post()

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch(
                "app.workers.notifications.RecommendationService",
                return_value=mock_rec_service,
            ),
            patch("app.workers.notifications.WeatherService") as weather_service,
            patch.object(httpx.AsyncClient, "post", post),
        ):
            weather_service.return_value.get_tomorrow_weather = AsyncMock()
            result = await process_scheduled_notification({"job_try": 1}, str(schedule.id))

        assert result == {"status": "sent", "outfit_id": str(outfit.id)}
        assert [c.args[0] for c in post.call_args_list] == ["https://ntfy.sh/test-topic"]
        forecast = weather_service.return_value.get_tomorrow_weather
        if notify_day_before:
            forecast.assert_awaited_once_with(Decimal(lat), Decimal(lon))
        else:
            forecast.assert_not_called()
        [row] = (
            (
                await db_session.execute(
                    select(Notification).where(Notification.outfit_id == outfit.id)
                )
            )
            .scalars()
            .all()
        )
        assert (row.channel, row.status) == ("ntfy", NotificationStatus.sent)

    @pytest.mark.asyncio
    async def test_bad_stored_timezone_targets_utc_today(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel
    ):
        schedule_user.timezone = "Mars/Olympus_Mons"
        schedule = _make_due_schedule(schedule_user)
        outfit = Outfit(
            user_id=schedule_user.id,
            occasion="casual",
            scheduled_for=datetime.now(UTC).date(),
            status=OutfitStatus.pending,
            source=OutfitSource.scheduled,
        )
        db_session.add_all([schedule, outfit])
        await db_session.commit()

        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(return_value=outfit)

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch(
                "app.workers.notifications.RecommendationService",
                return_value=mock_rec_service,
            ),
            patch("app.workers.notifications.WeatherService"),
            patch.object(httpx.AsyncClient, "post", _fake_post()),
        ):
            result = await process_scheduled_notification({"job_try": 1}, str(schedule.id))

        assert result == {"status": "sent", "outfit_id": str(outfit.id)}
        kwargs = mock_rec_service.generate_recommendation.call_args.kwargs
        assert kwargs["scheduled_date"] == datetime.now(UTC).date()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("readable", [True, False], ids=["readable", "unavailable"])
    async def test_the_events_of_the_day_are_passed_on_and_never_block_the_outfit(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel, readable
    ):
        schedule = _make_due_schedule(schedule_user)
        outfit = Outfit(
            user_id=schedule_user.id,
            occasion="casual",
            scheduled_for=datetime.now(UTC).date(),
            status=OutfitStatus.pending,
            source=OutfitSource.scheduled,
        )
        db_session.add_all([schedule, outfit])
        await db_session.commit()
        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(return_value=outfit)
        events = [MagicMock() for _ in range(5)]
        events_on = AsyncMock(
            **({"return_value": events} if readable else {"side_effect": CalendarError("no")})
        )

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch(
                "app.workers.notifications.RecommendationService",
                return_value=mock_rec_service,
            ),
            patch("app.workers.notifications.WeatherService"),
            patch("app.workers.notifications.CalendarService.events_on", events_on),
            patch.object(httpx.AsyncClient, "post", _fake_post()),
        ):
            result = await process_scheduled_notification({"job_try": 1}, str(schedule.id))

        assert result["status"] == "sent"
        kwargs = mock_rec_service.generate_recommendation.call_args.kwargs
        assert kwargs["events"] == (events[:3] if readable else [])
        assert events_on.await_args.args[1] == kwargs["scheduled_date"]

    @pytest.mark.asyncio
    async def test_only_disabled_channels_returns_skipped(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel
    ):
        ntfy_channel.enabled = False
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await process_scheduled_notification({"job_try": 1}, str(schedule.id))

        assert result == {"status": "skipped", "reason": "no_channels"}

    @pytest.mark.asyncio
    async def test_missing_schedule_returns_skipped(self, db_session: AsyncSession):
        ctx = {"job_try": 1}
        fake_id = str(uuid.uuid4())

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await process_scheduled_notification(ctx, fake_id)

        assert result == {"status": "skipped", "reason": "not_found"}

    @pytest.mark.asyncio
    async def test_deleted_user_returns_skipped(
        self, db_session: AsyncSession, schedule_user: User
    ):
        schedule_user.is_active = False
        await db_session.commit()

        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()

        ctx = {"job_try": 1}

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await process_scheduled_notification(ctx, str(schedule.id))

        assert result == {"status": "skipped", "reason": "user_not_found"}

    @pytest.mark.asyncio
    async def test_no_enabled_channels_returns_skipped(
        self, db_session: AsyncSession, schedule_user: User
    ):
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()

        ctx = {"job_try": 1}

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
        ):
            result = await process_scheduled_notification(ctx, str(schedule.id))

        assert result == {"status": "skipped", "reason": "no_channels"}

    @pytest.mark.asyncio
    async def test_user_channels_switched_off_skips_before_asking_the_ai(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel, monkeypatch
    ):
        monkeypatch.setattr(get_settings(), "user_notification_channels_enabled", False)
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()
        rec_service = MagicMock()
        rec_service.generate_recommendation = AsyncMock()
        post = _fake_post()

        with (
            _scheduled_job_patches(db_session, rec_service),
            patch.object(httpx.AsyncClient, "post", post),
        ):
            result = await process_scheduled_notification({"job_try": 1}, str(schedule.id))

        assert result == {"status": "skipped", "reason": "no_channels"}
        rec_service.generate_recommendation.assert_not_awaited()
        post.assert_not_called()

    @pytest.mark.asyncio
    async def test_value_error_from_ai_returns_skipped(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel
    ):
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()

        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(
            side_effect=ValueError("not enough items")
        )

        ctx = {"job_try": 1}

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch(
                "app.workers.notifications.RecommendationService",
                return_value=mock_rec_service,
            ),
            patch("app.workers.notifications.WeatherService"),
        ):
            result = await process_scheduled_notification(ctx, str(schedule.id))

        assert result["status"] == "skipped"
        assert "not enough items" in result["reason"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("job_try", [1, 2])
    async def test_failure_before_the_last_try_is_retried_later(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel, job_try
    ):
        schedule = _make_due_schedule(schedule_user, last_triggered_at=datetime.now(UTC))
        db_session.add(schedule)
        await db_session.commit()
        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(
            side_effect=RuntimeError("AI service down")
        )

        with pytest.raises(Retry) as raised, _scheduled_job_patches(db_session, mock_rec_service):
            await process_scheduled_notification({"job_try": job_try}, str(schedule.id))

        assert raised.value.defer_score == job_try * 5 * 60 * 1000
        await db_session.refresh(schedule)
        assert schedule.last_triggered_at is not None

    @pytest.mark.asyncio
    async def test_a_wardrobe_too_small_for_an_outfit_is_skipped_not_retried(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel
    ):
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()
        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(
            side_effect=InsufficientWardrobeError("Add a top and a bottom")
        )

        with _scheduled_job_patches(db_session, mock_rec_service):
            result = await process_scheduled_notification({"job_try": 1}, str(schedule.id))

        assert result == {"status": "skipped", "reason": "Add a top and a bottom"}

    @pytest.mark.asyncio
    async def test_a_coded_value_error_from_the_recommendation_is_skipped(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel
    ):
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()
        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(
            side_effect=CodedValueError("User location not set.", code="LOCATION_NOT_SET")
        )

        with _scheduled_job_patches(db_session, mock_rec_service):
            result = await process_scheduled_notification({"job_try": 1}, str(schedule.id))

        assert result == {"status": "skipped", "reason": "User location not set."}

    @pytest.mark.asyncio
    async def test_a_failing_ai_is_still_retried(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel
    ):
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()
        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(
            side_effect=AIRecommendationError("AI service is not available")
        )

        with pytest.raises(Retry), _scheduled_job_patches(db_session, mock_rec_service):
            await process_scheduled_notification({"job_try": 1}, str(schedule.id))

    @pytest.mark.asyncio
    async def test_failure_on_the_last_try_reraises(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel
    ):
        schedule = _make_due_schedule(schedule_user)
        db_session.add(schedule)
        await db_session.commit()
        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(
            side_effect=RuntimeError("AI service down")
        )

        with (
            pytest.raises(RuntimeError, match="AI service down"),
            _scheduled_job_patches(db_session, mock_rec_service),
        ):
            await process_scheduled_notification(
                {"job_try": WorkerSettings.max_tries}, str(schedule.id)
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("already_notified", [False, True], ids=["unsent", "notified"])
    async def test_retry_reuses_the_outfit_an_earlier_try_saved(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel, already_notified
    ):
        schedule = _make_due_schedule(schedule_user)
        outfit = _scheduled_outfit(schedule_user, schedule.occasion)
        db_session.add_all([schedule, outfit])
        await db_session.flush()
        if already_notified:
            db_session.add(
                Notification(
                    user_id=schedule_user.id,
                    outfit_id=outfit.id,
                    channel="ntfy",
                    status=NotificationStatus.retrying,
                    payload={},
                )
            )
        await db_session.commit()
        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock()
        post = _fake_post()
        ctx = {"job_try": 2, "enqueue_time": datetime.now(UTC) - timedelta(minutes=5)}

        with (
            _scheduled_job_patches(db_session, mock_rec_service),
            patch.object(httpx.AsyncClient, "post", post),
        ):
            result = await process_scheduled_notification(ctx, str(schedule.id))

        mock_rec_service.generate_recommendation.assert_not_called()
        assert result["outfit_id"] == str(outfit.id)
        assert post.call_count == (0 if already_notified else 1)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("change", "enqueued_after_outfit"),
        [
            ({"source": OutfitSource.manual}, False),
            ({"occasion": "formal"}, False),
            ({"scheduled_for": datetime.now(UTC).date() - timedelta(days=1)}, False),
            ({}, True),
        ],
        ids=["manual", "other-occasion", "yesterday", "made-before-this-job"],
    )
    async def test_retry_generates_when_no_outfit_belongs_to_this_job(
        self,
        db_session: AsyncSession,
        schedule_user: User,
        ntfy_channel,
        change,
        enqueued_after_outfit,
    ):
        schedule = _make_due_schedule(schedule_user)
        other = _scheduled_outfit(schedule_user, schedule.occasion)
        for field, value in change.items():
            setattr(other, field, value)
        fresh = _scheduled_outfit(schedule_user, schedule.occasion)
        db_session.add_all([schedule, other])
        await db_session.commit()
        await db_session.refresh(other)
        offset = timedelta(minutes=1 if enqueued_after_outfit else -5)
        ctx = {"job_try": 2, "enqueue_time": other.created_at + offset}

        async def generate(**_):
            db_session.add(fresh)
            await db_session.commit()
            return fresh

        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(side_effect=generate)

        with (
            _scheduled_job_patches(db_session, mock_rec_service),
            patch.object(httpx.AsyncClient, "post", _fake_post()),
        ):
            result = await process_scheduled_notification(ctx, str(schedule.id))

        mock_rec_service.generate_recommendation.assert_awaited_once()
        assert result["outfit_id"] == str(fresh.id)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("notify_day_before", "expected"),
        [(False, date(2026, 3, 13)), (True, date(2026, 3, 14))],
        ids=["same-day", "day-before"],
    )
    async def test_retry_after_midnight_keeps_the_enqueue_day(
        self,
        db_session: AsyncSession,
        schedule_user: User,
        ntfy_channel,
        notify_day_before,
        expected,
    ):
        schedule_user.timezone = "America/New_York"
        schedule = _make_due_schedule(schedule_user, notify_day_before=notify_day_before)
        outfit = _scheduled_outfit(schedule_user, schedule.occasion)
        db_session.add(schedule)
        await db_session.commit()

        async def generate(**_):
            db_session.add(outfit)
            await db_session.commit()
            return outfit

        mock_rec_service = MagicMock()
        mock_rec_service.generate_recommendation = AsyncMock(side_effect=generate)
        ctx = {"job_try": 2, "enqueue_time": datetime(2026, 3, 14, 3, 58, tzinfo=UTC)}

        with (
            _scheduled_job_patches(db_session, mock_rec_service),
            patch.object(httpx.AsyncClient, "post", _fake_post()),
        ):
            await process_scheduled_notification(ctx, str(schedule.id))

        call = mock_rec_service.generate_recommendation.await_args
        assert call.kwargs["scheduled_date"] == expected


def _scheduled_outfit(user: User, occasion: str) -> Outfit:
    return Outfit(
        user_id=user.id,
        occasion=occasion,
        scheduled_for=datetime.now(UTC).date(),
        status=OutfitStatus.pending,
        source=OutfitSource.scheduled,
    )


def _scheduled_job_patches(db_session: AsyncSession, rec_service: MagicMock) -> ExitStack:
    stack = ExitStack()
    stack.enter_context(patch("app.workers.notifications.get_db_session", return_value=db_session))
    stack.enter_context(patch.object(db_session, "close", new_callable=AsyncMock))
    stack.enter_context(
        patch("app.workers.notifications.RecommendationService", return_value=rec_service)
    )
    stack.enter_context(patch("app.workers.notifications.WeatherService"))
    return stack


def _shirts(count: int) -> list[ClothingItem]:
    return [ClothingItem(type="shirt", name=f"Shirt {n}") for n in range(1, count + 1)]


class TestWashReminderMessage:
    @pytest.mark.parametrize(
        ("items", "body"),
        [
            (_shirts(1), "1 item needs washing: Shirt 1"),
            (_shirts(3), "3 items need washing: Shirt 1, Shirt 2, Shirt 3"),
            (
                _shirts(7),
                "7 items need washing: Shirt 1, Shirt 2, Shirt 3, Shirt 4, Shirt 5 and 2 more",
            ),
            ([ClothingItem(type="jeans")], "1 item needs washing: jeans"),
        ],
        ids=["singular", "plural", "summarised", "unnamed"],
    )
    def test_body_lists_the_items(self, items, body):
        assert wash_reminder_message(items).body == body

    def test_links_to_the_wardrobe(self, monkeypatch):
        settings = Settings(_env_file=None, app_url="https://x.com")
        monkeypatch.setattr("app.workers.notifications.get_settings", lambda: settings)

        message = wash_reminder_message(_shirts(1))

        assert message.title == "Laundry Reminder"
        assert message.url == "https://x.com/dashboard/wardrobe"
        assert message.url_label == "View Wardrobe"
        assert message.data == {"screen": "wardrobe"}


def _http_response(url: str, status_code: int = 200) -> httpx.Response:
    request = httpx.Request("POST", url)
    if status_code != 200:
        return httpx.Response(status_code, text="boom", request=request)
    if url == EXPO_PUSH_URL:
        return httpx.Response(200, json={"data": {"status": "ok", "id": "t1"}}, request=request)
    return httpx.Response(200, json={"id": "m1"}, request=request)


def _fake_post(failures: dict[str, int] | None = None) -> AsyncMock:
    async def post(url, **kwargs):
        return _http_response(url, (failures or {}).get(url, 200))

    return AsyncMock(side_effect=post)


def _posts_to(post: AsyncMock, urls: set[str]) -> list:
    return [c for c in post.call_args_list if c.args[0] in urls]


class TestWashReminderChannels:
    @pytest_asyncio.fixture
    async def dirty_user(self, db_session: AsyncSession, schedule_user: User) -> User:
        db_session.add(
            ClothingItem(
                user_id=schedule_user.id,
                image_path="items/jeans.jpg",
                type="jeans",
                name="Black Jeans",
                needs_wash=True,
            )
        )
        await db_session.commit()
        return schedule_user

    async def _add_channel(
        self, db_session: AsyncSession, user: User, channel: str, config: dict, priority: int
    ) -> None:
        db_session.add(
            NotificationSettings(
                user_id=user.id,
                channel=channel,
                enabled=True,
                priority=priority,
                config=config,
            )
        )
        await db_session.commit()

    async def _run(self, db_session: AsyncSession, post: AsyncMock) -> None:
        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(httpx.AsyncClient, "post", post),
        ):
            await _check_wash_reminders_inner({})

    async def _reminders(self, db_session: AsyncSession, user: User) -> list[Notification]:
        result = await db_session.execute(
            select(Notification).where(
                Notification.user_id == user.id,
                Notification.payload["type"].astext == "wash_reminder",
            )
        )
        return list(result.scalars().all())

    @pytest.mark.asyncio
    async def test_bad_stored_timezone_still_gets_reminder(
        self, db_session: AsyncSession, dirty_user: User
    ):
        dirty_user.timezone = "Mars/Olympus_Mons"
        await db_session.commit()
        topic = f"laundry-{uuid.uuid4().hex[:12]}"
        await self._add_channel(
            db_session, dirty_user, "ntfy", {"server": "https://ntfy.sh", "topic": topic}, 1
        )

        await self._run(db_session, _fake_post())

        [reminder] = await self._reminders(db_session, dirty_user)
        assert reminder.status == NotificationStatus.sent

    @pytest.mark.parametrize(
        ("channel", "config", "url"),
        [
            (
                "mattermost",
                {"webhook_url": "https://chat.example.com/hooks/{key}"},
                "https://chat.example.com/hooks/{key}",
            ),
            (
                "ntfy",
                {"server": "https://ntfy.example.com", "topic": "laundry-{key}"},
                "https://ntfy.example.com/laundry-{key}",
            ),
            ("expo_push", {"push_token": "ExponentPushToken[{key}]"}, EXPO_PUSH_URL),
        ],
    )
    @pytest.mark.asyncio
    async def test_single_channel_user_gets_reminder_on_the_stored_target(
        self, db_session: AsyncSession, dirty_user: User, channel, config, url
    ):
        # Earlier tests leave dirty items behind, so a unique key picks out this user's send.
        key = uuid.uuid4().hex
        stored = {name: value.format(key=key) for name, value in config.items()}
        await self._add_channel(db_session, dirty_user, channel, stored, 1)
        post = _fake_post()

        await self._run(db_session, post)

        [call] = [c for c in post.call_args_list if key in str(c)]
        assert call.args[0] == url.format(key=key)
        assert "Black Jeans" in str(call.kwargs)
        [reminder] = await self._reminders(db_session, dirty_user)
        assert reminder.channel == channel
        assert reminder.status == NotificationStatus.sent

    @pytest.mark.asyncio
    async def test_user_channels_switched_off_sends_no_reminder(
        self, db_session: AsyncSession, dirty_user: User, monkeypatch
    ):
        monkeypatch.setattr(get_settings(), "user_notification_channels_enabled", False)
        await self._add_channel(
            db_session, dirty_user, "ntfy", {"server": "https://ntfy.sh", "topic": "laundry"}, 1
        )
        post = _fake_post()

        await self._run(db_session, post)

        post.assert_not_called()
        assert await self._reminders(db_session, dirty_user) == []

    @pytest.mark.asyncio
    async def test_tries_channels_in_priority_order_until_one_succeeds(
        self, db_session: AsyncSession, dirty_user: User
    ):
        topic = f"laundry-{uuid.uuid4().hex[:12]}"
        ntfy_url = f"https://ntfy.example.com/{topic}"
        webhook = f"https://chat.example.com/hooks/{uuid.uuid4().hex}"
        token = f"ExponentPushToken[{uuid.uuid4().hex}]"
        await self._add_channel(db_session, dirty_user, "expo_push", {"push_token": token}, 3)
        await self._add_channel(
            db_session,
            dirty_user,
            "ntfy",
            {"server": "https://ntfy.example.com", "topic": topic},
            2,
        )
        await self._add_channel(db_session, dirty_user, "mattermost", {"webhook_url": webhook}, 1)
        post = _fake_post({webhook: 500})

        await self._run(db_session, post)

        calls = _posts_to(post, {webhook, ntfy_url})
        assert [c.args[0] for c in calls] == [webhook, ntfy_url]
        assert not [c for c in _posts_to(post, {EXPO_PUSH_URL}) if c.kwargs["json"]["to"] == token]
        rows = {
            (r.channel, r.status, r.error_message, r.sent_at is not None)
            for r in await self._reminders(db_session, dirty_user)
        }
        assert rows == {
            ("mattermost", NotificationStatus.failed, "HTTP 500: boom", False),
            ("ntfy", NotificationStatus.sent, None, True),
        }

    @pytest.mark.asyncio
    async def test_broken_channel_is_logged_and_next_channel_still_tried(
        self, db_session: AsyncSession, dirty_user: User, caplog
    ):
        webhook = f"https://chat.example.com/hooks/{uuid.uuid4().hex}"
        await self._add_channel(db_session, dirty_user, "ntfy", {"server": "https://x.com"}, 1)
        await self._add_channel(db_session, dirty_user, "mattermost", {"webhook_url": webhook}, 2)
        post = _fake_post()

        await self._run(db_session, post)

        assert len(_posts_to(post, {webhook})) == 1
        broken = [
            r for r in caplog.records if "ntfy" in r.getMessage() and r.levelname == "WARNING"
        ]
        assert broken
        rows = {
            (r.channel, r.status, r.error_message)
            for r in await self._reminders(db_session, dirty_user)
        }
        assert rows == {
            ("ntfy", NotificationStatus.failed, "Field required"),
            ("mattermost", NotificationStatus.sent, None),
        }

    @pytest.mark.asyncio
    async def test_all_channels_failing_records_each_error_and_retries_next_run(
        self, db_session: AsyncSession, dirty_user: User
    ):
        topic = f"laundry-{uuid.uuid4().hex[:12]}"
        ntfy_url = f"https://ntfy.example.com/{topic}"
        webhook = f"https://chat.example.com/hooks/{uuid.uuid4().hex}"
        await self._add_channel(db_session, dirty_user, "mattermost", {"webhook_url": webhook}, 1)
        await self._add_channel(
            db_session,
            dirty_user,
            "ntfy",
            {"server": "https://ntfy.example.com", "topic": topic},
            2,
        )

        await self._run(db_session, _fake_post({webhook: 500, ntfy_url: 503}))

        failed = {
            (r.channel, r.status, r.error_message, r.sent_at)
            for r in await self._reminders(db_session, dirty_user)
        }
        assert failed == {
            ("mattermost", NotificationStatus.failed, "HTTP 500: boom", None),
            ("ntfy", NotificationStatus.failed, "HTTP 503: boom", None),
        }

        await self._run(db_session, _fake_post())

        rows = {(r.channel, r.status) for r in await self._reminders(db_session, dirty_user)}
        assert rows == {
            ("mattermost", NotificationStatus.failed),
            ("ntfy", NotificationStatus.failed),
            ("mattermost", NotificationStatus.sent),
        }


class TestRetryFailedNotifications:
    WEBHOOK = "https://chat.example.com/hooks/retry"

    @pytest_asyncio.fixture(autouse=True)
    async def only_this_tests_retries(self, db_session: AsyncSession):
        await db_session.execute(
            delete(Notification).where(Notification.status == NotificationStatus.retrying)
        )
        await db_session.commit()

    # The lock's Redis client is module-level and would stay bound to an earlier test's closed
    # event loop, so each test gets its own client and the real lock runs.
    @pytest_asyncio.fixture(autouse=True)
    async def redis_on_this_loop(self, monkeypatch):
        monkeypatch.setattr(redis_lock, "_redis_pool", None)
        yield
        if redis_lock._redis_pool is not None:
            await redis_lock._redis_pool.aclose()

    @pytest.mark.parametrize(
        ("config", "enabled", "user_active", "with_outfit", "attempts", "http_status", "expected"),
        [
            (
                {"webhook_url": WEBHOOK},
                True,
                True,
                True,
                1,
                200,
                (NotificationStatus.sent, 2, None),
            ),
            (
                {"webhook_url": WEBHOOK},
                True,
                True,
                True,
                1,
                500,
                (NotificationStatus.retrying, 2, "HTTP 500: boom"),
            ),
            (
                {"webhook_url": WEBHOOK},
                True,
                True,
                True,
                2,
                500,
                (NotificationStatus.failed, 3, "HTTP 500: boom"),
            ),
            ({}, True, True, True, 1, 200, (NotificationStatus.failed, 2, "Field required")),
            (
                {"webhook_url": WEBHOOK},
                False,
                True,
                True,
                1,
                200,
                (NotificationStatus.failed, 2, "Channel mattermost not configured or disabled"),
            ),
            (
                {"webhook_url": WEBHOOK},
                True,
                True,
                False,
                1,
                200,
                (NotificationStatus.failed, 2, "Outfit not found"),
            ),
            (
                {"webhook_url": WEBHOOK},
                True,
                False,
                True,
                1,
                200,
                (NotificationStatus.failed, 2, "User not found"),
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_retry_outcome_sets_the_row_status(
        self,
        db_session: AsyncSession,
        schedule_user: User,
        config,
        enabled,
        user_active,
        with_outfit,
        attempts,
        http_status,
        expected,
    ):
        schedule_user.is_active = user_active
        db_session.add(
            NotificationSettings(
                user_id=schedule_user.id,
                channel="mattermost",
                enabled=enabled,
                priority=1,
                config=config,
            )
        )
        outfit = Outfit(
            user_id=schedule_user.id,
            occasion="casual",
            scheduled_for=datetime.now(UTC).date(),
            status=OutfitStatus.pending,
            source=OutfitSource.scheduled,
        )
        db_session.add(outfit)
        await db_session.flush()
        notification = Notification(
            user_id=schedule_user.id,
            outfit_id=outfit.id if with_outfit else None,
            channel="mattermost",
            status=NotificationStatus.retrying,
            payload={"occasion": "casual"},
            attempts=attempts,
            error_message="HTTP 500: first attempt",
        )
        db_session.add(notification)
        await db_session.commit()

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(httpx.AsyncClient, "post", _fake_post({self.WEBHOOK: http_status})),
        ):
            await retry_failed_notifications({})

        await db_session.refresh(notification)
        status, attempts_after, error = expected
        assert (notification.status, notification.attempts, notification.error_message) == (
            status,
            attempts_after,
            error,
        )

    @pytest.mark.asyncio
    async def test_a_retry_due_while_user_channels_are_off_fails_for_good(
        self, db_session: AsyncSession, schedule_user: User, ntfy_channel, monkeypatch
    ):
        monkeypatch.setattr(get_settings(), "user_notification_channels_enabled", False)
        outfit = _scheduled_outfit(schedule_user, "casual")
        db_session.add(outfit)
        await db_session.flush()
        notification = Notification(
            user_id=schedule_user.id,
            outfit_id=outfit.id,
            channel="ntfy",
            status=NotificationStatus.retrying,
            payload={"occasion": "casual"},
            attempts=1,
        )
        db_session.add(notification)
        await db_session.commit()
        post = _fake_post()

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(httpx.AsyncClient, "post", post),
        ):
            await retry_failed_notifications({})

        post.assert_not_called()
        await db_session.refresh(notification)
        assert notification.status == NotificationStatus.failed

    # A database error is charged as an attempt; a lock error happens before anything is sent,
    # so it is not.
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("failing", "broken_after"),
        [
            pytest.param("database", (NotificationStatus.retrying, 2, "division by zero"), id="db"),
            pytest.param("lock", (NotificationStatus.retrying, 1, None), id="lock"),
        ],
    )
    async def test_one_failing_retry_does_not_stall_the_batch(
        self, db_session: AsyncSession, schedule_user: User, failing, broken_after
    ):
        db_session.add(
            NotificationSettings(
                user_id=schedule_user.id,
                channel="mattermost",
                enabled=True,
                priority=1,
                config={"webhook_url": self.WEBHOOK},
            )
        )
        notifications = []
        for _ in range(2):
            outfit = Outfit(
                user_id=schedule_user.id,
                occasion="casual",
                scheduled_for=datetime.now(UTC).date(),
                status=OutfitStatus.pending,
                source=OutfitSource.scheduled,
            )
            db_session.add(outfit)
            await db_session.flush()
            notifications.append(
                Notification(
                    user_id=schedule_user.id,
                    outfit_id=outfit.id,
                    channel="mattermost",
                    status=NotificationStatus.retrying,
                    payload={"occasion": "casual"},
                    attempts=1,
                )
            )
        db_session.add_all(notifications)
        await db_session.commit()
        broken, healthy = notifications
        broken_id = broken.id
        retry = NotificationDispatcher.retry_notification
        lock = redis_lock.distributed_lock

        async def retry_or_abort_the_transaction(self, notification):
            if failing == "database" and notification.id == broken_id:
                await self.db.execute(text("SELECT 1 / 0"))
            return await retry(self, notification)

        def lock_or_lose_redis(name, **kwargs):
            if failing == "lock" and name == f"notif-retry:{broken_id}":
                raise ConnectionError("Redis went away")
            return lock(name, **kwargs)

        with (
            patch("app.workers.notifications.get_db_session", return_value=db_session),
            patch.object(db_session, "close", new_callable=AsyncMock),
            patch.object(httpx.AsyncClient, "post", _fake_post({self.WEBHOOK: 200})),
            patch.object(
                NotificationDispatcher, "retry_notification", retry_or_abort_the_transaction
            ),
            patch("app.workers.notifications.distributed_lock", lock_or_lose_redis),
        ):
            await retry_failed_notifications({})

        for notification in notifications:
            await db_session.refresh(notification)
        assert (healthy.status, healthy.attempts) == (NotificationStatus.sent, 2)
        status, attempts, error = broken_after
        assert (broken.status, broken.attempts) == (status, attempts)
        assert (error in broken.error_message) if error else broken.error_message is None


# ── Worker registry ──


class TestWorkerFunctionRegistry:
    def test_process_scheduled_notification_is_registered(self):
        func_names = [f.__name__ for f in WorkerSettings.functions]
        assert "process_scheduled_notification" in func_names

    def test_registry_is_exactly_the_enqueued_and_cron_functions(self):
        func_names = {f.__name__ for f in WorkerSettings.functions}
        expected = {
            "tag_item_image",
            "process_scheduled_notification",
            "retry_failed_notifications",
            "check_scheduled_notifications",
            "check_wash_reminders",
            "update_learning_profiles",
        }
        assert func_names == expected
