from datetime import date
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus
from app.models.user import User
from app.schemas.outfit import normalize_seasons
from app.services.item_scorer import season_for_user
from app.services.studio_service import StudioService


async def _items(db_session: AsyncSession, user: User, *types: str) -> list[ClothingItem]:
    items = [
        ClothingItem(
            id=uuid4(),
            user_id=user.id,
            type=item_type,
            image_path=f"test/{uuid4()}.jpg",
            status=ItemStatus.ready,
        )
        for item_type in types
    ]
    db_session.add_all(items)
    await db_session.commit()
    return items


async def _create(service: StudioService, user: User, items, **kwargs):
    defaults = {
        "occasion": "casual",
        "name": "Seasons",
        "scheduled_for": None,
        "mark_worn": False,
        "source_item_id": None,
    }
    return await service.create_from_scratch(
        user=user, item_ids=[i.id for i in items], **{**defaults, **kwargs}
    )


def test_seasons_come_out_in_calendar_order_once_each():
    assert normalize_seasons(["Winter", "fall", "autumn"]) == ["fall", "winter"]
    assert normalize_seasons([]) == []


def test_all_season_stands_alone():
    assert normalize_seasons(["summer", "all-season"]) == ["all-season"]
    assert normalize_seasons(["spring", "summer", "fall", "winter"]) == ["all-season"]


def test_an_unknown_season_is_refused():
    with pytest.raises(ValueError):
        normalize_seasons(["monsoon"])


def test_the_season_flips_south_of_the_equator():
    january = date(2026, 1, 15)
    assert season_for_user(User(location_lat=45.5), january) == "winter"
    assert season_for_user(User(location_lat=-33.9), january) == "summer"
    assert season_for_user(User(location_lat=None), january) == "winter"


@pytest.mark.asyncio
async def test_an_outfit_worn_instead_gets_the_season_of_its_day(db_session, test_user):
    shirt, jeans, hoodie = await _items(db_session, test_user, "t-shirt", "jeans", "hoodie")
    service = StudioService(db_session)
    worn_on = date(date.today().year - 1, 7, 10)
    suggestion = await _create(service, test_user, [shirt, jeans], scheduled_for=worn_on)
    await db_session.commit()

    replacement = await service.create_wore_instead(
        user=test_user,
        original_outfit_id=suggestion.id,
        item_ids=[hoodie.id, jeans.id],
        rating=None,
        comment=None,
        scheduled_for=None,
    )
    await db_session.commit()

    assert replacement.seasons == [season_for_user(test_user, worn_on)]


@pytest.mark.asyncio
async def test_clone_and_wear_today_keep_the_seasons(db_session, test_user):
    shirt, jeans = await _items(db_session, test_user, "t-shirt", "jeans")
    service = StudioService(db_session)
    original = await _create(
        service, test_user, [shirt, jeans], seasons=["fall", "winter"], scheduled_for=date.today()
    )
    await db_session.commit()

    clone = await service.clone_to_lookbook(
        user=test_user, source_outfit_id=original.id, name="Copy"
    )
    await db_session.commit()
    assert clone.seasons == ["fall", "winter"]

    worn = await service.wear_today(user=test_user, template_id=clone.id, scheduled_for=None)
    await db_session.commit()
    assert worn.seasons == ["fall", "winter"]


@pytest.mark.asyncio
async def test_a_worn_outfit_may_change_its_seasons(db_session, test_user):
    shirt, jeans = await _items(db_session, test_user, "t-shirt", "jeans")
    service = StudioService(db_session)
    outfit = await _create(
        service,
        test_user,
        [shirt, jeans],
        seasons=["summer"],
        scheduled_for=date.today(),
        mark_worn=True,
    )
    await db_session.commit()

    updated = await service.patch_outfit(
        user=test_user, outfit_id=outfit.id, name=None, items=None, seasons=["spring", "summer"]
    )
    await db_session.commit()
    assert updated.seasons == ["spring", "summer"]


@pytest.mark.asyncio
async def test_the_api_saves_returns_and_patches_the_seasons(
    client: AsyncClient, db_session, test_user, auth_headers
):
    shirt, jeans = await _items(db_session, test_user, "t-shirt", "jeans")

    created = await client.post(
        "/api/v1/outfits/studio",
        json={
            "items": [str(shirt.id), str(jeans.id)],
            "occasion": "casual",
            "seasons": ["winter", "fall"],
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["seasons"] == ["fall", "winter"]
    # Clients older than seasons read the first one.
    assert body["season"] == "fall"

    patched = await client.patch(
        f"/api/v1/outfits/{body['id']}", json={"seasons": ["summer"]}, headers=auth_headers
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["seasons"] == ["summer"]

    rejected = await client.patch(
        f"/api/v1/outfits/{body['id']}", json={"seasons": ["monsoon"]}, headers=auth_headers
    )
    assert rejected.status_code == 422


@pytest.mark.asyncio
async def test_the_single_season_of_older_clients_still_works(
    client: AsyncClient, db_session, test_user, auth_headers
):
    shirt, jeans = await _items(db_session, test_user, "shirt", "jeans")

    resp = await client.post(
        "/api/v1/outfits/suggestions",
        json={"items": [str(shirt.id), str(jeans.id)], "occasion": "office", "season": "Autumn"},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["seasons"] == ["fall"]
    assert resp.json()["season"] == "fall"


@pytest.mark.asyncio
async def test_the_list_filters_by_season_with_all_season_outfits(
    client: AsyncClient, db_session, test_user, auth_headers
):
    shirt, jeans = await _items(db_session, test_user, "t-shirt", "jeans")
    service = StudioService(db_session)
    winter = await _create(service, test_user, [shirt, jeans], seasons=["fall", "winter"])
    summer = await _create(service, test_user, [shirt, jeans], seasons=["summer"])
    always = await _create(service, test_user, [shirt, jeans], seasons=["all-season"])
    unset = await _create(service, test_user, [shirt, jeans])
    await db_session.commit()

    listed = await client.get("/api/v1/outfits?season=winter&page_size=50", headers=auth_headers)
    assert listed.status_code == 200, listed.text
    ids = {o["id"] for o in listed.json()["outfits"]}
    assert str(winter.id) in ids
    assert str(always.id) in ids
    assert str(summer.id) not in ids
    assert str(unset.id) not in ids

    unknown = await client.get("/api/v1/outfits?season=monsoon", headers=auth_headers)
    assert unknown.status_code == 422
