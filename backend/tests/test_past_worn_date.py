from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.models.item import ClothingItem, ItemHistory, ItemStatus
from app.utils.timezone import get_user_today


async def _item(db_session, user_id, item_type="t-shirt"):
    item = ClothingItem(
        id=uuid4(),
        user_id=user_id,
        type=item_type,
        image_path=f"test/{item_type}-{uuid4()}.jpg",
        status=ItemStatus.ready,
        primary_color="blue",
    )
    db_session.add(item)
    await db_session.commit()
    return item


async def _set_timezone(db_session, user, timezone):
    user.timezone = timezone
    await db_session.commit()


async def _history_count(db_session, item_id):
    return await db_session.scalar(
        select(func.count()).select_from(ItemHistory).where(ItemHistory.item_id == item_id)
    )


class TestItemWearOnAPastDate:
    @pytest.mark.asyncio
    async def test_a_wear_last_week_counts_and_sets_last_worn(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        item = await _item(db_session, test_user.id)
        last_week = get_user_today(test_user) - timedelta(days=7)

        response = await client.post(
            f"/api/v1/items/{item.id}/wear",
            json={"worn_at": last_week.isoformat()},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["wear_count"] == 1
        assert body["last_worn_at"] == last_week.isoformat()
        history = await client.get(f"/api/v1/items/{item.id}/history", headers=auth_headers)
        assert [entry["worn_at"] for entry in history.json()] == [last_week.isoformat()]

    @pytest.mark.asyncio
    async def test_an_older_wear_logged_late_keeps_the_later_last_worn_date(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        item = await _item(db_session, test_user.id)
        today = get_user_today(test_user)
        await client.post(f"/api/v1/items/{item.id}/wear", json={}, headers=auth_headers)

        response = await client.post(
            f"/api/v1/items/{item.id}/wear",
            json={"worn_at": (today - timedelta(days=10)).isoformat()},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["wear_count"] == 2
        assert response.json()["last_worn_at"] == today.isoformat()

    @pytest.mark.asyncio
    async def test_a_wear_in_the_future_is_refused_and_records_nothing(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        item = await _item(db_session, test_user.id)
        tomorrow = get_user_today(test_user) + timedelta(days=1)

        response = await client.post(
            f"/api/v1/items/{item.id}/wear",
            json={"worn_at": tomorrow.isoformat()},
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "WORN_DATE_IN_FUTURE"
        await db_session.refresh(item)
        assert item.wear_count == 0
        assert await _history_count(db_session, item.id) == 0

    @pytest.mark.asyncio
    async def test_future_is_judged_by_the_users_own_today(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        utc_today = datetime.now(UTC).date()
        timezone = next(
            zone
            for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago")
            if datetime.now(ZoneInfo(zone)).date() != utc_today
        )
        await _set_timezone(db_session, test_user, timezone)
        item = await _item(db_session, test_user.id)
        users_today = datetime.now(ZoneInfo(timezone)).date()

        accepted = await client.post(
            f"/api/v1/items/{item.id}/wear",
            json={"worn_at": users_today.isoformat()},
            headers=auth_headers,
        )
        refused = await client.post(
            f"/api/v1/items/{item.id}/wear",
            json={"worn_at": (users_today + timedelta(days=1)).isoformat()},
            headers=auth_headers,
        )

        assert accepted.status_code == 200, accepted.text
        assert refused.status_code == 400

    @pytest.mark.asyncio
    async def test_a_wear_from_before_the_last_wash_does_not_make_the_item_dirty(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        item = await _item(db_session, test_user.id)
        today = get_user_today(test_user)
        await client.post(f"/api/v1/items/{item.id}/wear", json={}, headers=auth_headers)
        washed = await client.post(
            f"/api/v1/items/{item.id}/wash",
            json={"washed_at": (today - timedelta(days=2)).isoformat()},
            headers=auth_headers,
        )
        assert washed.status_code == 200, washed.text

        before_wash = await client.post(
            f"/api/v1/items/{item.id}/wear",
            json={"worn_at": (today - timedelta(days=5)).isoformat()},
            headers=auth_headers,
        )
        on_wash_day = await client.post(
            f"/api/v1/items/{item.id}/wear",
            json={"worn_at": (today - timedelta(days=2)).isoformat()},
            headers=auth_headers,
        )

        assert before_wash.json()["wear_count"] == 2
        assert before_wash.json()["wears_since_wash"] == 0
        assert on_wash_day.json()["wear_count"] == 3
        assert on_wash_day.json()["wears_since_wash"] == 1


class TestWashLoggedOutOfOrder:
    @pytest.mark.asyncio
    async def test_an_older_wash_logged_late_leaves_the_wash_cutoff_alone(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        item = await _item(db_session, test_user.id)
        today = get_user_today(test_user)
        newer_wash = today - timedelta(days=2)
        await client.post(
            f"/api/v1/items/{item.id}/wear",
            json={"worn_at": (today - timedelta(days=4)).isoformat()},
            headers=auth_headers,
        )
        await client.post(
            f"/api/v1/items/{item.id}/wash",
            json={"washed_at": newer_wash.isoformat()},
            headers=auth_headers,
        )
        worn_since = await client.post(
            f"/api/v1/items/{item.id}/wear", json={}, headers=auth_headers
        )
        assert worn_since.json()["wears_since_wash"] == 1

        response = await client.post(
            f"/api/v1/items/{item.id}/wash",
            json={"washed_at": (today - timedelta(days=10)).isoformat()},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["last_washed_at"] == newer_wash.isoformat()
        assert body["wears_since_wash"] == 1
        assert body["needs_wash"] == worn_since.json()["needs_wash"]
        history = await client.get(f"/api/v1/items/{item.id}/wash-history", headers=auth_headers)
        assert len(history.json()) == 2


class TestWashDateInTheFuture:
    async def _worn_item(self, client, db_session, test_user, auth_headers):
        item = await _item(db_session, test_user.id)
        await client.post(f"/api/v1/items/{item.id}/wear", json={}, headers=auth_headers)
        return item

    @pytest.mark.asyncio
    async def test_a_wash_in_the_future_is_refused_and_changes_nothing(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        item = await self._worn_item(client, db_session, test_user, auth_headers)
        tomorrow = get_user_today(test_user) + timedelta(days=1)

        response = await client.post(
            f"/api/v1/items/{item.id}/wash",
            json={"washed_at": tomorrow.isoformat()},
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "WASH_DATE_IN_FUTURE"
        await db_session.refresh(item)
        assert item.last_washed_at is None
        assert item.wears_since_wash == 1
        history = await client.get(f"/api/v1/items/{item.id}/wash-history", headers=auth_headers)
        assert history.json() == []

    @pytest.mark.asyncio
    async def test_a_wash_today_or_in_the_past_still_works(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        item = await self._worn_item(client, db_session, test_user, auth_headers)
        today = get_user_today(test_user)

        past = await client.post(
            f"/api/v1/items/{item.id}/wash",
            json={"washed_at": (today - timedelta(days=3)).isoformat()},
            headers=auth_headers,
        )
        await client.post(f"/api/v1/items/{item.id}/wear", json={}, headers=auth_headers)
        todays = await client.post(
            f"/api/v1/items/{item.id}/wash",
            json={"washed_at": today.isoformat()},
            headers=auth_headers,
        )

        assert past.status_code == 200, past.text
        assert todays.status_code == 200, todays.text
        assert todays.json()["last_washed_at"] == today.isoformat()

    @pytest.mark.asyncio
    async def test_future_wash_is_judged_by_the_users_own_today(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        utc_today = datetime.now(UTC).date()
        timezone = next(
            zone
            for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago")
            if datetime.now(ZoneInfo(zone)).date() != utc_today
        )
        await _set_timezone(db_session, test_user, timezone)
        item = await self._worn_item(client, db_session, test_user, auth_headers)
        users_today = datetime.now(ZoneInfo(timezone)).date()

        refused = await client.post(
            f"/api/v1/items/{item.id}/wash",
            json={"washed_at": (users_today + timedelta(days=1)).isoformat()},
            headers=auth_headers,
        )
        accepted = await client.post(
            f"/api/v1/items/{item.id}/wash",
            json={"washed_at": users_today.isoformat()},
            headers=auth_headers,
        )

        assert refused.status_code == 400
        assert accepted.status_code == 200, accepted.text


class TestOutfitWornOnAPastDate:
    async def _template(self, client, db_session, test_user, auth_headers):
        items = [
            await _item(db_session, test_user.id, item_type)
            for item_type in ("t-shirt", "jeans", "sneakers")
        ]
        created = await client.post(
            "/api/v1/outfits/studio",
            json={"items": [str(i.id) for i in items], "occasion": "casual", "name": "Weekend"},
            headers=auth_headers,
        )
        assert created.status_code == 201
        return created.json()["id"], items

    @pytest.mark.asyncio
    async def test_a_lookbook_outfit_worn_last_week_is_dated_then(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        template_id, items = await self._template(client, db_session, test_user, auth_headers)
        last_week = get_user_today(test_user) - timedelta(days=7)

        response = await client.post(
            f"/api/v1/outfits/{template_id}/wear-today",
            json={"scheduled_for": last_week.isoformat()},
            headers=auth_headers,
        )

        assert response.status_code == 200, response.text
        assert response.json()["scheduled_for"] == last_week.isoformat()
        for item in items:
            await db_session.refresh(item)
            assert item.last_worn_at == last_week

    @pytest.mark.asyncio
    async def test_a_lookbook_outfit_worn_tomorrow_is_refused(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        template_id, items = await self._template(client, db_session, test_user, auth_headers)
        tomorrow = get_user_today(test_user) + timedelta(days=1)

        response = await client.post(
            f"/api/v1/outfits/{template_id}/wear-today",
            json={"scheduled_for": tomorrow.isoformat()},
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "WORN_DATE_IN_FUTURE"
        for item in items:
            assert await _history_count(db_session, item.id) == 0

    @pytest.mark.asyncio
    async def test_a_studio_outfit_marked_worn_for_tomorrow_is_refused(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        item = await _item(db_session, test_user.id)
        tomorrow = get_user_today(test_user) + timedelta(days=1)

        response = await client.post(
            "/api/v1/outfits/studio",
            json={
                "items": [str(item.id)],
                "occasion": "casual",
                "scheduled_for": tomorrow.isoformat(),
                "mark_worn": True,
            },
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "WORN_DATE_IN_FUTURE"
        await db_session.refresh(item)
        assert item.wear_count == 0
        assert await _history_count(db_session, item.id) == 0

    @pytest.mark.asyncio
    async def test_a_studio_outfit_planned_for_tomorrow_is_still_created(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        item = await _item(db_session, test_user.id)
        tomorrow = get_user_today(test_user) + timedelta(days=1)

        response = await client.post(
            "/api/v1/outfits/studio",
            json={
                "items": [str(item.id)],
                "occasion": "casual",
                "scheduled_for": tomorrow.isoformat(),
                "mark_worn": False,
            },
            headers=auth_headers,
        )

        assert response.status_code == 201, response.text
        assert response.json()["scheduled_for"] == tomorrow.isoformat()
        await db_session.refresh(item)
        assert item.wear_count == 0

    @pytest.mark.asyncio
    async def test_wearing_something_instead_on_a_future_date_is_refused(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        planned = await _item(db_session, test_user.id)
        instead = await _item(db_session, test_user.id, "jeans")
        today = get_user_today(test_user)
        tomorrow = today + timedelta(days=1)
        original = await client.post(
            "/api/v1/outfits/studio",
            json={
                "items": [str(planned.id)],
                "occasion": "casual",
                "scheduled_for": today.isoformat(),
            },
            headers=auth_headers,
        )
        assert original.status_code == 201

        response = await client.post(
            f"/api/v1/outfits/{original.json()['id']}/wore-instead",
            json={"items": [str(instead.id)], "scheduled_for": tomorrow.isoformat()},
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "WORN_DATE_IN_FUTURE"
        await db_session.refresh(instead)
        assert instead.wear_count == 0
        assert await _history_count(db_session, instead.id) == 0

    @pytest.mark.asyncio
    async def test_feedback_naming_what_was_worn_instead_for_a_future_outfit_is_refused(
        self, client: AsyncClient, db_session, test_user, auth_headers
    ):
        planned = await _item(db_session, test_user.id)
        instead = await _item(db_session, test_user.id, "jeans")
        tomorrow = get_user_today(test_user) + timedelta(days=1)
        original = await client.post(
            "/api/v1/outfits/studio",
            json={
                "items": [str(planned.id)],
                "occasion": "casual",
                "scheduled_for": tomorrow.isoformat(),
            },
            headers=auth_headers,
        )
        assert original.status_code == 201

        response = await client.post(
            f"/api/v1/outfits/{original.json()['id']}/feedback",
            json={"accepted": False, "wore_instead_items": [str(instead.id)]},
            headers=auth_headers,
        )

        assert response.status_code == 400
        assert response.json()["error_code"] == "WORN_DATE_IN_FUTURE"
        assert await _history_count(db_session, instead.id) == 0
