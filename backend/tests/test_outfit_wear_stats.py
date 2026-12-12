from datetime import date
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient

from app.models.item import ClothingItem, ItemStatus
from app.services.outfit_service import OutfitService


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


async def _template(client, auth_headers, item_ids, name):
    response = await client.post(
        "/api/v1/outfits/studio",
        json={"items": item_ids, "occasion": "casual", "name": name},
        headers=auth_headers,
    )
    assert response.status_code == 201
    return response.json()["id"]


async def _wear(client, auth_headers, template_id, day):
    response = await client.post(
        f"/api/v1/outfits/{template_id}/wear-today",
        json={"scheduled_for": day},
        headers=auth_headers,
    )
    assert response.status_code == 200
    return response.json()["id"]


async def _lookbook(client, auth_headers, **params):
    response = await client.get(
        "/api/v1/outfits", params={"is_lookbook": True, **params}, headers=auth_headers
    )
    assert response.status_code == 200
    return {outfit["id"]: outfit for outfit in response.json()["outfits"]}


@pytest.mark.asyncio
async def test_lookbook_cards_carry_wear_count_and_last_worn_date(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    worn_twice = await _template(client, auth_headers, item_ids, "Worn twice")
    never_worn = await _template(client, auth_headers, item_ids, "Never worn")
    await _wear(client, auth_headers, worn_twice, "2026-10-05")
    await _wear(client, auth_headers, worn_twice, "2026-10-01")

    listed = await _lookbook(client, auth_headers)

    assert listed[worn_twice]["wear_count"] == 2
    assert listed[worn_twice]["last_worn_at"] == "2026-10-05"
    assert listed[never_worn]["wear_count"] == 0
    assert listed[never_worn]["last_worn_at"] is None


@pytest.mark.asyncio
async def test_a_wear_the_user_said_did_not_happen_is_not_counted(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    template = await _template(client, auth_headers, item_ids, "Look")
    await _wear(client, auth_headers, template, "2026-10-01")
    denied = await _wear(client, auth_headers, template, "2026-10-08")
    response = await client.post(
        f"/api/v1/outfits/{denied}/feedback",
        json={"actually_worn": False},
        headers=auth_headers,
    )
    assert response.status_code == 200

    listed = await _lookbook(client, auth_headers)

    assert listed[template]["wear_count"] == 1
    assert listed[template]["last_worn_at"] == "2026-10-01"


@pytest.mark.asyncio
async def test_a_template_and_its_wear_on_one_page_each_count_their_own_wear(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    template = await _template(client, auth_headers, item_ids, "Look")
    wear = await _wear(client, auth_headers, template, "2026-10-01")

    response = await client.get("/api/v1/outfits", headers=auth_headers)
    listed = {outfit["id"]: outfit for outfit in response.json()["outfits"]}

    assert listed[template]["wear_count"] == 1
    assert listed[wear]["wear_count"] == 1
    assert listed[wear]["last_worn_at"] == "2026-10-01"


@pytest.mark.asyncio
async def test_wear_stats_helper_covers_every_requested_outfit(db_session, test_user):
    assert await OutfitService(db_session).get_wear_stats([]) == {}

    missing = uuid4()
    stats = await OutfitService(db_session).get_wear_stats([missing])

    assert stats[missing].count == 0
    assert stats[missing].last_worn_at is None


@pytest.mark.asyncio
async def test_not_worn_filter_hides_lookbook_outfits_that_were_worn(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    worn = await _template(client, auth_headers, item_ids, "Worn")
    never_worn = await _template(client, auth_headers, item_ids, "Never worn")
    await _wear(client, auth_headers, worn, date.today().isoformat())

    assert list(await _lookbook(client, auth_headers, not_worn=True)) == [never_worn]
    assert list(await _lookbook(client, auth_headers, not_worn=False)) == [worn]


@pytest.mark.asyncio
async def test_not_worn_filter_counts_a_denied_wear_as_not_worn(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    template = await _template(client, auth_headers, item_ids, "Look")
    worn = await _template(client, auth_headers, item_ids, "Worn")
    await _wear(client, auth_headers, worn, "2026-10-02")
    denied = await _wear(client, auth_headers, template, "2026-10-01")
    await client.post(
        f"/api/v1/outfits/{denied}/feedback",
        json={"actually_worn": False},
        headers=auth_headers,
    )

    assert list(await _lookbook(client, auth_headers, not_worn=True)) == [template]


@pytest.mark.asyncio
async def test_a_lookbook_copy_worn_on_its_own_is_not_a_wear_of_its_source(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    source = await client.post(
        "/api/v1/outfits/studio",
        json={
            "items": item_ids,
            "occasion": "casual",
            "scheduled_for": "2026-10-01",
            "mark_worn": True,
        },
        headers=auth_headers,
    )
    assert source.status_code == 201
    source_id = source.json()["id"]
    copy = await client.post(
        f"/api/v1/outfits/{source_id}/clone-to-lookbook",
        json={"name": "Saved look"},
        headers=auth_headers,
    )
    assert copy.status_code == 200
    response = await client.post(
        f"/api/v1/outfits/{copy.json()['id']}/feedback", json={"worn": True}, headers=auth_headers
    )
    assert response.status_code == 200

    stats = await OutfitService(db_session).get_wear_stats([UUID(source_id)])

    assert stats[UUID(source_id)].count == 1


@pytest.mark.asyncio
async def test_select_all_bulk_delete_honours_the_not_worn_filter(
    client: AsyncClient, db_session, test_user, auth_headers
):
    item_ids = await _items(db_session, test_user.id)
    worn = await _template(client, auth_headers, item_ids, "Worn")
    never_worn = await _template(client, auth_headers, item_ids, "Never worn")
    await _wear(client, auth_headers, worn, "2026-10-01")

    response = await client.post(
        "/api/v1/outfits/bulk/delete",
        json={"select_all": True, "filters": {"is_lookbook": True, "not_worn": True}},
        headers=auth_headers,
    )

    assert response.status_code == 200
    assert response.json()["deleted"] == 1
    remaining = await _lookbook(client, auth_headers)
    assert list(remaining) == [worn]
    assert never_worn not in remaining


async def _sortable_lookbook(client, auth_headers, db_session, test_user):
    item_ids = await _items(db_session, test_user.id)
    ids = {}
    for name in ("A", "B", "C", "D", "E", "F"):
        ids[name] = await _template(client, auth_headers, item_ids, name)
    await _wear(client, auth_headers, ids["A"], "2026-08-01")
    await _wear(client, auth_headers, ids["A"], "2026-09-01")
    await _wear(client, auth_headers, ids["B"], "2026-10-03")
    await _wear(client, auth_headers, ids["C"], "2026-10-02")
    await _wear(client, auth_headers, ids["F"], "2026-10-02")
    return ids


async def _lookbook_order(client, auth_headers, **params):
    response = await client.get(
        "/api/v1/outfits", params={"is_lookbook": True, **params}, headers=auth_headers
    )
    assert response.status_code == 200
    return [outfit["id"] for outfit in response.json()["outfits"]]


@pytest.mark.asyncio
async def test_default_lookbook_order_is_newest_first(
    client: AsyncClient, db_session, test_user, auth_headers
):
    ids = await _sortable_lookbook(client, auth_headers, db_session, test_user)

    order = await _lookbook_order(client, auth_headers)

    assert order == [ids[name] for name in "FEDCBA"]


@pytest.mark.asyncio
async def test_least_worn_sort_puts_never_worn_first_then_fewest_wears_then_oldest_wear(
    client: AsyncClient, db_session, test_user, auth_headers
):
    ids = await _sortable_lookbook(client, auth_headers, db_session, test_user)

    order = await _lookbook_order(client, auth_headers, sort_by="least_worn")

    assert order == [ids[name] for name in "EDFCBA"]


@pytest.mark.asyncio
async def test_worn_longest_ago_sort_orders_by_last_wear_with_never_worn_first(
    client: AsyncClient, db_session, test_user, auth_headers
):
    ids = await _sortable_lookbook(client, auth_headers, db_session, test_user)

    order = await _lookbook_order(client, auth_headers, sort_by="worn_longest_ago")

    assert order == [ids[name] for name in "EDAFCB"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sort_by", "expected"), [("least_worn", "EDFCBA"), ("worn_longest_ago", "EDAFCB")]
)
async def test_wear_sorts_keep_one_order_across_pages(
    client: AsyncClient, db_session, test_user, auth_headers, sort_by, expected
):
    ids = await _sortable_lookbook(client, auth_headers, db_session, test_user)

    pages = [
        await _lookbook_order(client, auth_headers, sort_by=sort_by, page=page, page_size=4)
        for page in (1, 2)
    ]

    assert [len(page) for page in pages] == [4, 2]
    assert pages[0] + pages[1] == [ids[name] for name in expected]


@pytest.mark.asyncio
async def test_wear_sort_ignores_wears_the_user_denied(
    client: AsyncClient, db_session, test_user, auth_headers
):
    ids = await _sortable_lookbook(client, auth_headers, db_session, test_user)
    denied = await _wear(client, auth_headers, ids["B"], "2026-11-01")
    await client.post(
        f"/api/v1/outfits/{denied}/feedback", json={"actually_worn": False}, headers=auth_headers
    )

    order = await _lookbook_order(client, auth_headers, sort_by="worn_longest_ago")

    assert order == [ids[name] for name in "EDAFCB"]


@pytest.mark.asyncio
async def test_wear_sort_combines_with_the_not_worn_filter(
    client: AsyncClient, db_session, test_user, auth_headers
):
    ids = await _sortable_lookbook(client, auth_headers, db_session, test_user)

    order = await _lookbook_order(client, auth_headers, sort_by="least_worn", not_worn=True)

    assert order == [ids["E"], ids["D"]]


@pytest.mark.asyncio
async def test_unknown_sort_value_is_rejected(client: AsyncClient, auth_headers):
    response = await client.get(
        "/api/v1/outfits", params={"sort_by": "most_worn"}, headers=auth_headers
    )

    assert response.status_code == 422
