"""Change 00 regression fixtures for the reliability upgrade.

These tests describe behaviour that must be fixed by the later ledger-backed
wear endpoint.  They do not touch production data.
"""

from datetime import date
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import delete

from app.models.item import ClothingItem, ItemStatus
from app.models.user import User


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
async def test_existing_pending_outfit_can_record_its_exact_historical_wear_date(
    client: AsyncClient, db_session, test_user, auth_headers
):
    """Regression fixture for a saved 13-Nov outfit confirmed on 14-Nov.

    It intentionally uses synthetic IDs and never represents a real wardrobe.
    """
    try:
        item_ids = await _four_ready_items(db_session, test_user.id)
        scheduled_for = date(2026, 11, 13)
        requested_worn_on = date(2026, 11, 12)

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

        response = await client.post(
            f"/api/v1/outfits/{outfit_id}/feedback",
            json={
                "worn": True,
                "accepted": True,
                "actually_worn": True,
                "worn_on": requested_worn_on.isoformat(),
            },
            headers=auth_headers,
        )
        assert response.status_code == 200, response.text

        # Current feedback ignores worn_on and substitutes get_user_today(). Keep
        # only that known defect expected; setup/write failures must fail normally.
        if response.json()["worn_at"] != requested_worn_on.isoformat():
            pytest.xfail(
                "Change 02: feedback has no requested worn_on contract and records the current local day"
            )

        assert response.json()["worn_at"] == requested_worn_on.isoformat()
        for item_id in item_ids:
            history = await client.get(f"/api/v1/items/{item_id}/history", headers=auth_headers)
            assert history.status_code == 200, history.text
            entries = [entry for entry in history.json() if entry["outfit"]["id"] == outfit_id]
            assert len(entries) == 1
            assert entries[0]["worn_at"] == requested_worn_on.isoformat()

            item = await client.get(f"/api/v1/items/{item_id}", headers=auth_headers)
            assert item.status_code == 200, item.text
            assert item.json()["wear_count"] == 1
            assert item.json()["last_worn_at"] == requested_worn_on.isoformat()
    finally:
        await db_session.execute(delete(User).where(User.id == test_user.id))
        await db_session.commit()
