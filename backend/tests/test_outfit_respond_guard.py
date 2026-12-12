from datetime import date
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.outfit import Outfit, OutfitSource, OutfitStatus, UserFeedback


@pytest.fixture(autouse=True)
def cleared_suggestions():
    with patch("app.api.outfits.clear_suggestions", AsyncMock()) as clear:
        yield clear


async def _outfit(
    db_session: AsyncSession,
    user_id,
    *,
    source: OutfitSource = OutfitSource.scheduled,
    worn_at: date | None = None,
    actually_worn: bool | None = None,
) -> str:
    outfit = Outfit(
        user_id=user_id,
        occasion="casual",
        scheduled_for=date.today(),
        status=OutfitStatus.pending,
        source=source,
    )
    if worn_at is not None or actually_worn is not None:
        outfit.feedback = UserFeedback(worn_at=worn_at, actually_worn=actually_worn)
    db_session.add(outfit)
    await db_session.commit()
    return str(outfit.id)


@pytest.mark.parametrize("action", ["accept", "reject"])
@pytest.mark.parametrize(
    "kwargs",
    [
        {"worn_at": date.today()},
        {"worn_at": date.today(), "source": OutfitSource.manual},
        {"source": OutfitSource.manual},
    ],
    ids=["worn", "worn-studio", "studio"],
)
async def test_respond_refuses_worn_or_studio_outfit(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers, action, kwargs
):
    outfit_id = await _outfit(db_session, test_user.id, **kwargs)

    response = await client.post(f"/api/v1/outfits/{outfit_id}/{action}", headers=auth_headers)

    assert response.status_code == 409
    assert response.json()["error_code"] == "OUTFIT_NOT_AWAITING_RESPONSE"
    db_session.expire_all()
    outfit = await db_session.get(Outfit, outfit_id)
    assert outfit.status == OutfitStatus.pending
    assert outfit.responded_at is None


@pytest.mark.parametrize(
    ("action", "expected"),
    [("accept", OutfitStatus.accepted), ("reject", OutfitStatus.rejected)],
)
async def test_respond_still_works_for_pending_suggestion(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers, action, expected
):
    outfit_id = await _outfit(db_session, test_user.id)

    response = await client.post(f"/api/v1/outfits/{outfit_id}/{action}", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["status"] == expected.value


@pytest.mark.parametrize("action", ["accept", "reject"])
async def test_respond_works_when_user_said_not_worn(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers, action
):
    outfit_id = await _outfit(db_session, test_user.id, worn_at=date.today(), actually_worn=False)

    response = await client.post(f"/api/v1/outfits/{outfit_id}/{action}", headers=auth_headers)

    assert response.status_code == 200


@pytest.mark.parametrize(
    "kwargs",
    [
        {"worn_at": date.today()},
        {"source": OutfitSource.manual},
    ],
    ids=["worn", "studio"],
)
async def test_feedback_keeps_status_but_saves_rating_for_worn_or_studio_outfit(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers, kwargs
):
    outfit_id = await _outfit(db_session, test_user.id, **kwargs)

    response = await client.post(
        f"/api/v1/outfits/{outfit_id}/feedback",
        headers=auth_headers,
        json={"accepted": True, "rating": 4},
    )

    assert response.status_code == 200
    assert response.json()["rating"] == 4
    assert response.json()["accepted"] is None
    db_session.expire_all()
    outfit = await db_session.get(Outfit, outfit_id)
    assert outfit.status == OutfitStatus.pending
    assert outfit.responded_at is None


async def test_feedback_still_accepts_pending_suggestion(
    client: AsyncClient, db_session: AsyncSession, test_user, auth_headers
):
    outfit_id = await _outfit(db_session, test_user.id)

    response = await client.post(
        f"/api/v1/outfits/{outfit_id}/feedback",
        headers=auth_headers,
        json={"accepted": True, "rating": 4},
    )

    assert response.status_code == 200
    assert response.json()["accepted"] is True
    db_session.expire_all()
    outfit = await db_session.get(Outfit, outfit_id)
    assert outfit.status == OutfitStatus.accepted
