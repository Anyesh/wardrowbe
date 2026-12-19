import os
import subprocess
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.models.outfit import Outfit, OutfitSource, OutfitStatus

PREVIOUS = "921b8d3bc2b8"


def _alembic(*args: str) -> None:
    env = {**os.environ, "DATABASE_URL": os.environ["TEST_DATABASE_URL"]}
    subprocess.run(["python", "-m", "alembic", *args], env=env, check=True, capture_output=True)


@pytest.mark.asyncio
async def test_clears_only_generated_wore_instead_names(db_session: AsyncSession, test_user: User):
    user_id = test_user.id
    await db_session.commit()
    _alembic("downgrade", PREVIOUS)
    try:
        # Rows are written as the outfits table stood at that revision, not through the model,
        # whose later columns (such as seasons) the older table does not have yet.
        old_outfits = sa.table(
            "outfits",
            sa.column("id"),
            sa.column("user_id"),
            sa.column("occasion"),
            sa.column("source"),
            sa.column("status"),
            sa.column("replaces_outfit_id"),
            sa.column("name"),
        )
        original_id = uuid4()

        def outfit(occasion: str, name: str | None, replaces: UUID | None) -> dict:
            return {
                "id": uuid4(),
                "user_id": user_id,
                "occasion": occasion,
                "source": OutfitSource.manual.value,
                "status": OutfitStatus.pending.value,
                "replaces_outfit_id": replaces,
                "name": name,
            }

        rows = {
            "generated": outfit("casual", "Casual (wore instead)", original_id),
            "multiword": outfit("date_night", "Date_Night (wore instead)", original_id),
            "renamed": outfit("casual", "My favourite look", original_id),
            "kept": outfit("casual", "Casual (wore instead)", None),
        }
        await db_session.execute(
            sa.insert(old_outfits),
            [{**outfit("casual", None, None), "id": original_id}, *rows.values()],
        )
        await db_session.commit()
        ids = {key: row["id"] for key, row in rows.items()}
    finally:
        _alembic("upgrade", "head")

    db_session.expire_all()
    assert (await db_session.get(Outfit, ids["generated"])).name is None
    assert (await db_session.get(Outfit, ids["multiword"])).name is None
    assert (await db_session.get(Outfit, ids["renamed"])).name == "My favourite look"
    assert (await db_session.get(Outfit, ids["kept"])).name == "Casual (wore instead)"
