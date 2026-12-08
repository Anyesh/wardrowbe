from datetime import date
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus
from app.models.outfit import PAIRING_OCCASION, Outfit, OutfitItem, OutfitSource, OutfitStatus
from app.models.user import User


def _item(user_id, item_type: str) -> ClothingItem:
    return ClothingItem(
        user_id=user_id,
        type=item_type,
        image_path=f"test/{uuid4()}.jpg",
        status=ItemStatus.ready,
    )


def _outfit(user_id, items, **kwargs) -> Outfit:
    fields = {
        "occasion": "casual",
        "scheduled_for": date.today(),
        "status": OutfitStatus.pending,
        "source": OutfitSource.manual,
    }
    fields.update(kwargs)
    outfit = Outfit(user_id=user_id, **fields)
    outfit.items = [
        OutfitItem(item_id=item.id, position=position) for position, item in enumerate(items)
    ]
    return outfit


async def _seed(db_session: AsyncSession, user_id) -> tuple[dict[str, ClothingItem], dict]:
    items = {name: _item(user_id, name) for name in ("shirt", "jeans", "sneakers", "skirt")}
    db_session.add_all(items.values())
    await db_session.flush()
    shirt, jeans, sneakers, skirt = (items[k] for k in ("shirt", "jeans", "sneakers", "skirt"))
    outfits = {
        "dated": _outfit(user_id, [shirt, jeans, sneakers]),
        "lookbook": _outfit(user_id, [shirt, skirt, sneakers], scheduled_for=None, name="Look"),
        "without-shirt": _outfit(user_id, [jeans, sneakers]),
        "pairing-from-shirt": _outfit(
            user_id,
            [shirt, jeans],
            occasion=PAIRING_OCCASION,
            source=OutfitSource.pairing,
            source_item_id=shirt.id,
        ),
        "pairing-with-shirt": _outfit(
            user_id,
            [skirt, shirt],
            occasion=PAIRING_OCCASION,
            source=OutfitSource.external,
            source_item_id=skirt.id,
        ),
        "pairing-without-shirt": _outfit(
            user_id,
            [jeans, sneakers],
            occasion=PAIRING_OCCASION,
            source=OutfitSource.pairing,
            source_item_id=jeans.id,
        ),
    }
    db_session.add_all(outfits.values())
    await db_session.commit()
    return items, {str(outfit.id): key for key, outfit in outfits.items()}


@pytest.mark.parametrize("entry_point", ["list", "bulk-delete"])
@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({}, {"dated", "lookbook", "pairing-from-shirt", "pairing-with-shirt"}),
        ({"is_pairing": False}, {"dated", "lookbook"}),
        ({"is_pairing": True}, {"pairing-from-shirt", "pairing-with-shirt"}),
    ],
)
async def test_item_filter_selects_outfits_that_contain_the_item(
    client: AsyncClient,
    db_session: AsyncSession,
    test_user,
    auth_headers,
    entry_point,
    extra,
    expected,
):
    user_id = test_user.id
    items, keys_by_id = await _seed(db_session, user_id)
    filters = {"item_id": str(items["shirt"].id), **extra}

    if entry_point == "list":
        response = await client.get("/api/v1/outfits", params=filters, headers=auth_headers)
        assert response.status_code == 200
        body = response.json()
        matched = {outfit["id"] for outfit in body["outfits"]}
        assert body["total"] == len(expected)
    else:
        response = await client.post(
            "/api/v1/outfits/bulk/delete",
            json={"select_all": True, "filters": filters},
            headers=auth_headers,
        )
        assert response.status_code == 200
        db_session.expire_all()
        remaining = await db_session.scalars(select(Outfit.id).where(Outfit.user_id == user_id))
        matched = set(keys_by_id) - {str(outfit_id) for outfit_id in remaining}

    assert {keys_by_id[outfit_id] for outfit_id in matched} == expected


async def test_pairing_filter_without_item_splits_every_outfit(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
):
    _, keys_by_id = await _seed(db_session, test_user.id)

    response = await client.get(
        "/api/v1/outfits", params={"is_pairing": False}, headers=auth_headers
    )

    assert response.status_code == 200
    matched = {keys_by_id[outfit["id"]] for outfit in response.json()["outfits"]}
    assert matched == {"dated", "lookbook", "without-shirt"}


async def test_pairings_list_filtered_by_item_includes_pairings_it_is_a_partner_in(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
):
    items, keys_by_id = await _seed(db_session, test_user.id)

    response = await client.get(
        "/api/v1/pairings", params={"item_id": str(items["shirt"].id)}, headers=auth_headers
    )

    assert response.status_code == 200
    body = response.json()
    assert {keys_by_id[p["id"]] for p in body["pairings"]} == {
        "pairing-from-shirt",
        "pairing-with-shirt",
    }
    assert body["total"] == 2


@pytest.mark.parametrize("path", ["/api/v1/outfits", "/api/v1/pairings"])
async def test_an_item_in_no_outfit_lists_nothing(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers, path
):
    await _seed(db_session, test_user.id)
    unused = _item(test_user.id, "coat")
    db_session.add(unused)
    await db_session.commit()

    response = await client.get(path, params={"item_id": str(unused.id)}, headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["total"] == 0


@pytest.mark.parametrize("path", ["/api/v1/outfits", "/api/v1/pairings"])
async def test_another_users_item_lists_none_of_their_outfits(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers, path
):
    other_id = uuid4()
    other = User(
        id=other_id,
        external_id=f"other-{other_id}",
        email=f"other-{other_id}@example.com",
        display_name="Other",
        timezone="UTC",
        is_active=True,
        onboarding_completed=True,
        email_verified=True,
    )
    db_session.add(other)
    await db_session.flush()
    other_items, _ = await _seed(db_session, other.id)
    await _seed(db_session, test_user.id)

    response = await client.get(
        path, params={"item_id": str(other_items["shirt"].id)}, headers=auth_headers
    )

    assert response.status_code == 200
    assert response.json()["total"] == 0


@pytest.mark.parametrize("path", ["/api/v1/outfits", "/api/v1/pairings"])
async def test_item_filter_rejects_a_malformed_id(client: AsyncClient, auth_headers, path):
    response = await client.get(path, params={"item_id": "not-a-uuid"}, headers=auth_headers)

    assert response.status_code == 422


@pytest.mark.parametrize("path", ["/api/v1/outfits", "/api/v1/pairings"])
async def test_item_filter_requires_sign_in(client: AsyncClient, path):
    response = await client.get(path, params={"item_id": str(uuid4())})

    assert response.status_code == 401
