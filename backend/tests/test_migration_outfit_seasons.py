from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.models.outfit import Outfit, OutfitSource, OutfitStatus
from tests.migration_helpers import migration_downgrade

PREVIOUS = "a7d3c9e1f5b2"


def _outfit_row(user_id, season: str | None) -> dict:
    return {
        "id": uuid4(),
        "user_id": user_id,
        "occasion": "casual",
        "source": OutfitSource.manual.value,
        "status": OutfitStatus.pending.value,
        "season": season,
    }


@pytest.mark.asyncio
async def test_upgrade_turns_the_single_season_into_a_list(
    db_session: AsyncSession, test_user: User
):
    user_id = test_user.id
    legacy = {
        "autumn": "Autumn ",
        "winter": "winter",
        "blank": "  ",
        "none": None,
        "unknown": "Monsoon",
    }
    rows = {key: _outfit_row(user_id, season) for key, season in legacy.items()}
    old_outfits = sa.table("outfits", *(sa.column(name) for name in _outfit_row(user_id, None)))
    async with migration_downgrade(db_session, PREVIOUS):
        await db_session.execute(sa.insert(old_outfits), list(rows.values()))
        await db_session.commit()

    db_session.expire_all()
    stored = dict(
        (
            await db_session.execute(
                sa.select(Outfit.id, Outfit.seasons).where(Outfit.user_id == user_id)
            )
        ).all()
    )
    assert {key: stored[row["id"]] for key, row in rows.items()} == {
        "autumn": ["fall"],
        "winter": ["winter"],
        "blank": [],
        "none": [],
        "unknown": ["monsoon"],
    }


@pytest.mark.asyncio
async def test_downgrade_keeps_the_first_season(db_session: AsyncSession, test_user: User):
    outfits = {
        key: Outfit(
            user_id=test_user.id,
            occasion="casual",
            source=OutfitSource.manual,
            status=OutfitStatus.pending,
            seasons=seasons,
        )
        for key, seasons in {"two": ["summer", "fall"], "none": []}.items()
    }
    db_session.add_all(outfits.values())
    await db_session.flush()
    ids = {key: outfit.id for key, outfit in outfits.items()}

    old_outfits = sa.table("outfits", sa.column("id"), sa.column("season"))
    async with migration_downgrade(db_session, PREVIOUS):
        stored = dict(
            (
                await db_session.execute(
                    sa.select(old_outfits.c.id, old_outfits.c.season).where(
                        old_outfits.c.id.in_(ids.values())
                    )
                )
            ).all()
        )

    assert {key: stored[outfit_id] for key, outfit_id in ids.items()} == {
        "two": "summer",
        "none": None,
    }
