from datetime import date
from uuid import uuid4

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus
from app.models.user import User
from app.schemas.outfit import BoardPlacement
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


def _board(outfit) -> dict:
    return {oi.item_id: (oi.board_cx, oi.board_cy, oi.board_w, oi.board_z) for oi in outfit.items}


async def _create(service: StudioService, user: User, items, layout=None, **kwargs):
    defaults = {
        "occasion": "casual",
        "name": "Board",
        "scheduled_for": None,
        "mark_worn": False,
        "source_item_id": None,
    }
    return await service.create_from_scratch(
        user=user, item_ids=[i.id for i in items], layout=layout, **{**defaults, **kwargs}
    )


def test_board_placement_rejects_values_off_the_board():
    BoardPlacement(cx=0, cy=1, w=1, z=0)
    for bad in ({"cx": 1.2}, {"cy": -0.1}, {"w": 0}, {"z": -1}):
        with pytest.raises(ValidationError):
            BoardPlacement(**{"cx": 0.5, "cy": 0.5, "w": 0.3, "z": 0, **bad})


@pytest.mark.asyncio
async def test_create_stores_the_layout_and_leaves_unplaced_items_empty(db_session, test_user):
    shirt, jeans = await _items(db_session, test_user, "t-shirt", "jeans")
    service = StudioService(db_session)

    outfit = await _create(
        service, test_user, [shirt, jeans], {shirt.id: BoardPlacement(cx=0.3, cy=0.2, w=0.5, z=1)}
    )
    await db_session.commit()

    board = _board(outfit)
    assert board[shirt.id] == (0.3, 0.2, 0.5, 1)
    assert board[jeans.id] == (None, None, None, None)


@pytest.mark.asyncio
async def test_clone_and_wear_today_keep_the_layout(db_session, test_user):
    shirt, jeans = await _items(db_session, test_user, "t-shirt", "jeans")
    service = StudioService(db_session)
    layout = {
        shirt.id: BoardPlacement(cx=0.3, cy=0.2, w=0.5, z=1),
        jeans.id: BoardPlacement(cx=0.5, cy=0.6, w=0.4, z=0),
    }
    original = await _create(service, test_user, [shirt, jeans], layout, scheduled_for=date.today())
    await db_session.commit()

    clone = await service.clone_to_lookbook(
        user=test_user, source_outfit_id=original.id, name="Copy"
    )
    await db_session.commit()
    assert _board(clone) == _board(original)

    worn = await service.wear_today(user=test_user, template_id=clone.id, scheduled_for=None)
    await db_session.commit()
    assert _board(worn) == _board(original)


@pytest.mark.asyncio
async def test_patching_items_keeps_the_place_of_the_items_that_stay(db_session, test_user):
    shirt, jeans, shoes = await _items(db_session, test_user, "t-shirt", "jeans", "sneakers")
    service = StudioService(db_session)
    outfit = await _create(
        service,
        test_user,
        [shirt, jeans],
        {
            shirt.id: BoardPlacement(cx=0.3, cy=0.2, w=0.5, z=1),
            jeans.id: BoardPlacement(cx=0.5, cy=0.6, w=0.4, z=0),
        },
    )
    await db_session.commit()

    updated = await service.patch_outfit(
        user=test_user, outfit_id=outfit.id, name=None, items=[shirt.id, shoes.id]
    )
    await db_session.commit()

    board = _board(updated)
    assert set(board) == {shirt.id, shoes.id}
    assert board[shirt.id] == (0.3, 0.2, 0.5, 1)
    assert board[shoes.id] == (None, None, None, None)


@pytest.mark.asyncio
async def test_patching_items_with_part_of_the_layout_keeps_the_rest(db_session, test_user):
    shirt, jeans, shoes = await _items(db_session, test_user, "t-shirt", "jeans", "sneakers")
    service = StudioService(db_session)
    outfit = await _create(
        service,
        test_user,
        [shirt, jeans],
        {
            shirt.id: BoardPlacement(cx=0.3, cy=0.2, w=0.5, z=1),
            jeans.id: BoardPlacement(cx=0.5, cy=0.6, w=0.4, z=0),
        },
    )
    await db_session.commit()

    updated = await service.patch_outfit(
        user=test_user,
        outfit_id=outfit.id,
        name=None,
        items=[shirt.id, jeans.id, shoes.id],
        layout={shoes.id: BoardPlacement(cx=0.5, cy=0.9, w=0.3, z=2)},
    )
    await db_session.commit()

    board = _board(updated)
    assert board[shirt.id] == (0.3, 0.2, 0.5, 1)
    assert board[jeans.id] == (0.5, 0.6, 0.4, 0)
    assert board[shoes.id] == (0.5, 0.9, 0.3, 2)


@pytest.mark.asyncio
async def test_patching_only_the_layout_works_on_a_worn_outfit(db_session, test_user):
    shirt, jeans = await _items(db_session, test_user, "t-shirt", "jeans")
    service = StudioService(db_session)
    outfit = await _create(
        service, test_user, [shirt, jeans], None, scheduled_for=date.today(), mark_worn=True
    )
    await db_session.commit()

    updated = await service.patch_outfit(
        user=test_user,
        outfit_id=outfit.id,
        name=None,
        items=None,
        layout={jeans.id: BoardPlacement(cx=0.5, cy=0.7, w=0.45, z=0)},
    )
    await db_session.commit()

    board = _board(updated)
    assert board[jeans.id] == (0.5, 0.7, 0.45, 0)
    assert board[shirt.id] == (None, None, None, None)


@pytest.mark.asyncio
async def test_the_api_saves_and_returns_the_board(
    client: AsyncClient, db_session, test_user, auth_headers
):
    shirt, jeans = await _items(db_session, test_user, "t-shirt", "jeans")

    created = await client.post(
        "/api/v1/outfits/studio",
        json={
            "items": [str(shirt.id), str(jeans.id)],
            "occasion": "casual",
            "name": "Board",
            "layout": {str(shirt.id): {"cx": 0.3, "cy": 0.2, "w": 0.5, "z": 1}},
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    boards = {i["id"]: i["board"] for i in created.json()["items"]}
    assert boards[str(shirt.id)] == {"cx": 0.3, "cy": 0.2, "w": 0.5, "z": 1}
    assert boards[str(jeans.id)] is None

    patched = await client.patch(
        f"/api/v1/outfits/{created.json()['id']}",
        json={"layout": {str(jeans.id): {"cx": 0.5, "cy": 0.6, "w": 0.4, "z": 0}}},
        headers=auth_headers,
    )
    assert patched.status_code == 200, patched.text
    boards = {i["id"]: i["board"] for i in patched.json()["items"]}
    assert boards[str(jeans.id)] == {"cx": 0.5, "cy": 0.6, "w": 0.4, "z": 0}

    rejected = await client.patch(
        f"/api/v1/outfits/{created.json()['id']}",
        json={"layout": {str(jeans.id): {"cx": 2, "cy": 0.6, "w": 0.4, "z": 0}}},
        headers=auth_headers,
    )
    assert rejected.status_code == 422
