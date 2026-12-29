from datetime import date, timedelta
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select

from app.models.item import ClothingItem, ItemStatus
from app.models.learning import ItemPairScore


async def _items(db_session, user_id):
    items = [
        ClothingItem(
            id=uuid4(),
            user_id=user_id,
            type=item_type,
            image_path=f"test/{item_type}.jpg",
            status=ItemStatus.ready,
            primary_color="blue",
        )
        for item_type in ("t-shirt", "jeans", "sneakers")
    ]
    db_session.add_all(items)
    await db_session.commit()
    return [str(item.id) for item in items]


async def _history(client, auth_headers, item_id):
    response = await client.get(f"/api/v1/items/{item_id}/history", headers=auth_headers)
    assert response.status_code == 200
    return response.json()


@pytest.mark.asyncio
async def test_a_studio_outfit_marked_worn_appears_in_each_items_wear_history(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)

    created = await client.post(
        "/api/v1/outfits/studio",
        json={
            "items": item_ids,
            "occasion": "casual",
            "scheduled_for": "2026-10-01",
            "mark_worn": True,
        },
        headers=auth_headers,
    )

    assert created.status_code == 201
    outfit_id = created.json()["id"]
    for item_id in item_ids:
        [entry] = await _history(client, auth_headers, item_id)
        assert entry["worn_at"] == "2026-10-01"
        assert entry["occasion"] == "casual"
        assert entry["outfit"]["id"] == outfit_id


@pytest.mark.asyncio
async def test_worn_feedback_records_one_history_entry_per_item_even_when_sent_twice(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    created = await client.post(
        "/api/v1/outfits/studio",
        json={"items": item_ids, "occasion": "work", "scheduled_for": "2026-10-02"},
        headers=auth_headers,
    )
    outfit_id = created.json()["id"]

    for _ in range(2):
        response = await client.post(
            f"/api/v1/outfits/{outfit_id}/feedback", json={"worn": True}, headers=auth_headers
        )
        assert response.status_code == 200

    for item_id in item_ids:
        [entry] = await _history(client, auth_headers, item_id)
        assert entry["outfit"]["id"] == outfit_id
        assert entry["occasion"] == "work"
    item = await client.get(f"/api/v1/items/{item_ids[0]}", headers=auth_headers)
    assert item.json()["wear_count"] == 1


@pytest.mark.asyncio
async def test_worn_feedback_still_feeds_learning(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    created = await client.post(
        "/api/v1/outfits/studio",
        json={"items": item_ids, "occasion": "casual", "scheduled_for": "2026-10-03"},
        headers=auth_headers,
    )
    outfit_id = created.json()["id"]

    response = await client.post(
        f"/api/v1/outfits/{outfit_id}/feedback",
        json={"worn": True, "accepted": True, "rating": 5},
        headers=auth_headers,
    )

    assert response.status_code == 200
    pair_scores = await db_session.scalar(
        select(func.count()).select_from(ItemPairScore).where(ItemPairScore.user_id == test_user.id)
    )
    assert pair_scores == 3


@pytest.mark.asyncio
async def test_an_outfit_worn_from_the_lookbook_is_listed_as_worn(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    template = await client.post(
        "/api/v1/outfits/studio",
        json={"items": item_ids, "occasion": "casual"},
        headers=auth_headers,
    )
    assert template.status_code == 201
    not_worn = await client.post(
        "/api/v1/outfits/studio",
        json={"items": item_ids, "occasion": "casual", "scheduled_for": "2026-10-01"},
        headers=auth_headers,
    )
    assert not_worn.status_code == 201

    worn = await client.post(
        f"/api/v1/outfits/{template.json()['id']}/wear-today", json={}, headers=auth_headers
    )
    assert worn.status_code == 200

    listed = await client.get(
        "/api/v1/outfits",
        params={"worn": True, "is_lookbook": False},
        headers=auth_headers,
    )
    assert listed.status_code == 200
    assert [outfit["id"] for outfit in listed.json()["outfits"]] == [worn.json()["id"]]


async def _worn_outfit(client, auth_headers, item_ids):
    created = await client.post(
        "/api/v1/outfits/studio",
        json={"items": item_ids, "occasion": "casual", "scheduled_for": "2026-10-04"},
        headers=auth_headers,
    )
    outfit_id = created.json()["id"]
    worn = await client.post(
        f"/api/v1/outfits/{outfit_id}/feedback", json={"worn": True}, headers=auth_headers
    )
    assert worn.status_code == 200
    assert worn.json()["worn_at"] is not None
    return outfit_id


async def _didnt_wear(client, auth_headers, outfit_id):
    response = await client.post(
        f"/api/v1/outfits/{outfit_id}/feedback",
        json={"actually_worn": False},
        headers=auth_headers,
    )
    assert response.status_code == 200
    return response.json()


@pytest.mark.asyncio
async def test_answering_didnt_wear_undoes_the_outfits_wear(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    outfit_id = await _worn_outfit(client, auth_headers, item_ids)

    feedback = await _didnt_wear(client, auth_headers, outfit_id)

    assert feedback["worn_at"] is None
    assert feedback["actually_worn"] is False
    for item_id in item_ids:
        assert await _history(client, auth_headers, item_id) == []
        item = (await client.get(f"/api/v1/items/{item_id}", headers=auth_headers)).json()
        assert item["wear_count"] == 0
        assert item["last_worn_at"] is None
        assert item["wears_since_wash"] == 0
        assert item["needs_wash"] is False


@pytest.mark.asyncio
async def test_answering_didnt_wear_keeps_the_items_other_wears(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    logged = await client.post(
        f"/api/v1/items/{item_ids[0]}/wear",
        json={"worn_at": "2026-01-05"},
        headers=auth_headers,
    )
    assert logged.status_code == 200
    outfit_id = await _worn_outfit(client, auth_headers, item_ids)

    await _didnt_wear(client, auth_headers, outfit_id)
    await _didnt_wear(client, auth_headers, outfit_id)

    [entry] = await _history(client, auth_headers, item_ids[0])
    assert entry["worn_at"] == "2026-01-05"
    item = (await client.get(f"/api/v1/items/{item_ids[0]}", headers=auth_headers)).json()
    assert item["wear_count"] == 1
    assert item["last_worn_at"] == "2026-01-05"
    assert item["wears_since_wash"] == 1


@pytest.mark.asyncio
async def test_a_didnt_wear_outfit_is_not_listed_as_worn_or_kept_immutable(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    outfit_id = await _worn_outfit(client, auth_headers, item_ids)

    await _didnt_wear(client, auth_headers, outfit_id)

    listed = await client.get(
        "/api/v1/outfits", params={"worn": True, "is_lookbook": False}, headers=auth_headers
    )
    assert outfit_id not in [outfit["id"] for outfit in listed.json()["outfits"]]
    edited = await client.patch(
        f"/api/v1/outfits/{outfit_id}", json={"items": item_ids[:2]}, headers=auth_headers
    )
    assert edited.status_code == 200
    assert {item["id"] for item in edited.json()["items"]} == set(item_ids[:2])


@pytest.mark.asyncio
async def test_marking_worn_after_didnt_wear_counts_the_wear_again(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    outfit_id = await _worn_outfit(client, auth_headers, item_ids)
    await _didnt_wear(client, auth_headers, outfit_id)

    worn = await client.post(
        f"/api/v1/outfits/{outfit_id}/feedback", json={"worn": True}, headers=auth_headers
    )

    assert worn.json()["worn_at"] is not None
    assert worn.json()["actually_worn"] is not False
    [entry] = await _history(client, auth_headers, item_ids[0])
    assert entry["outfit"]["id"] == outfit_id
    item = (await client.get(f"/api/v1/items/{item_ids[0]}", headers=auth_headers)).json()
    assert item["wear_count"] == 1
    listed = await client.get(
        "/api/v1/outfits", params={"worn": True, "is_lookbook": False}, headers=auth_headers
    )
    assert outfit_id in [outfit["id"] for outfit in listed.json()["outfits"]]


@pytest.mark.asyncio
async def test_feedback_cannot_say_worn_and_didnt_wear_at_once(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    created = await client.post(
        "/api/v1/outfits/studio",
        json={"items": item_ids, "occasion": "casual", "scheduled_for": "2026-10-05"},
        headers=auth_headers,
    )

    response = await client.post(
        f"/api/v1/outfits/{created.json()['id']}/feedback",
        json={"worn": True, "actually_worn": False},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert await _history(client, auth_headers, item_ids[0]) == []


@pytest.mark.asyncio
async def test_answering_didnt_wear_leaves_wears_since_the_last_wash_alone(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    outfit_id = await _worn_outfit(client, auth_headers, item_ids)
    washed = await client.post(f"/api/v1/items/{item_ids[0]}/wash", json={}, headers=auth_headers)
    assert washed.status_code == 200
    logged = await client.post(f"/api/v1/items/{item_ids[0]}/wear", json={}, headers=auth_headers)
    assert logged.status_code == 200

    await _didnt_wear(client, auth_headers, outfit_id)

    item = (await client.get(f"/api/v1/items/{item_ids[0]}", headers=auth_headers)).json()
    assert item["wear_count"] == 1
    assert item["wears_since_wash"] == 1


@pytest.mark.asyncio
async def test_answering_didnt_wear_takes_back_a_wear_logged_before_an_older_wash(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    item_id = item_ids[0]
    today = date.today()
    wash_url = f"/api/v1/items/{item_id}/wash"
    first_wear = await client.post(f"/api/v1/items/{item_id}/wear", json={}, headers=auth_headers)
    assert first_wear.status_code == 200
    wash = await client.post(
        wash_url, json={"washed_at": (today - timedelta(days=1)).isoformat()}, headers=auth_headers
    )
    assert wash.status_code == 200
    outfit_id = await _worn_outfit(client, auth_headers, item_ids)
    older_wash = await client.post(
        wash_url, json={"washed_at": (today - timedelta(days=2)).isoformat()}, headers=auth_headers
    )
    assert older_wash.status_code == 200

    await _didnt_wear(client, auth_headers, outfit_id)

    item = (await client.get(f"/api/v1/items/{item_ids[0]}", headers=auth_headers)).json()
    assert item["wear_count"] == 1
    assert item["wears_since_wash"] == 0
