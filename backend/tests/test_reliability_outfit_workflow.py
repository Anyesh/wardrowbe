"""Change 00 regression fixtures for the reliability upgrade.

These tests describe behaviour that must be fixed by the later ledger-backed
wear endpoint.  They do not touch production data.
"""

from datetime import date
from uuid import uuid4

import pytest
from httpx import AsyncClient

from app.models.item import ClothingItem, ItemStatus


async def _four_ready_items(db_session, user_id):
    items = [
        ClothingItem(
            id=uuid4(),
            user_id=user_id,
            type=item_type,
            image_path=f"test/reliability-{position}.jpg",
            status=ItemStatus.ready,
            primary_color="blue",
        )
        for position, item_type in enumerate(("t-shirt", "sweater", "jeans", "sneakers"))
    ]
    db_session.add_all(items)
    await db_session.commit()
    return [str(item.id) for item in items]


@pytest.mark.asyncio
@pytest.mark.xfail(
    strict=True,
    reason="Change 02: feedback only records the current local day and has no requested worn_on contract",
)
async def test_existing_pending_outfit_can_record_its_exact_historical_wear_date(
    client: AsyncClient, db_session, test_user, auth_headers
):
    """Regression fixture for a saved 13-Nov outfit confirmed on 14-Nov.

    It intentionally uses synthetic IDs and never represents a real wardrobe.
    """
    item_ids = await _four_ready_items(db_session, test_user.id)
    scheduled_for = date(2026, 11, 13)

    saved = await client.post(
        "/api/v1/outfits/suggestions",
        json={
            "items": item_ids,
            "occasion": "casual",
            "name": "Synthetic historical regression outfit",
            "scheduled_for": scheduled_for.isoformat(),
        },
        headers=auth_headers,
    )
    assert saved.status_code == 201, saved.text
    outfit_id = saved.json()["id"]

    # The only current write route has no worn_on argument. Its known behaviour
    # is to write get_user_today(), which must not be mistaken for the requested
    # historical day.
    response = await client.post(
        f"/api/v1/outfits/{outfit_id}/feedback",
        json={"worn": True, "accepted": True, "actually_worn": True},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["worn_at"] == scheduled_for.isoformat()
