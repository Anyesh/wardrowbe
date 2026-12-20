from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.models.item import ClothingItem, ItemStatus
from tests.migration_helpers import migration_downgrade

PREVIOUS = "e3b8a5c7d2f4"
TABLES = {"item_graph_profiles", "item_graph_edges"}


async def _graph_tables(db: AsyncSession) -> set[str]:
    rows = await db.execute(
        sa.text(
            "SELECT table_name FROM information_schema.tables WHERE table_name LIKE 'item_graph_%'"
        )
    )
    return {r[0] for r in rows}


def _item(user_id) -> ClothingItem:
    return ClothingItem(
        user_id=user_id, type="shirt", image_path=f"test/{uuid4()}.jpg", status=ItemStatus.ready
    )


@pytest.mark.asyncio
async def test_downgrade_drops_only_graph_tables_and_keeps_items(
    db_session: AsyncSession, test_user: User
):
    item = _item(test_user.id)
    db_session.add(item)
    await db_session.commit()
    item_id = item.id

    assert TABLES <= await _graph_tables(db_session)
    async with migration_downgrade(db_session, PREVIOUS):
        assert await _graph_tables(db_session) == set()
        kept = await db_session.scalar(
            sa.select(sa.func.count()).select_from(ClothingItem).where(ClothingItem.id == item_id)
        )
        assert kept == 1  # a migração não mexe nos dados existentes

    assert TABLES <= await _graph_tables(db_session)


@pytest.mark.asyncio
async def test_edge_order_check_and_cascade_on_item_delete(
    db_session: AsyncSession, test_user: User
):
    first, second = _item(test_user.id), _item(test_user.id)
    db_session.add_all([first, second])
    await db_session.commit()
    low, high = sorted([first.id, second.id])

    edge = {"a": low, "b": high, "u": test_user.id}
    insert = sa.text(
        "INSERT INTO item_graph_edges (item_a_id, item_b_id, user_id, weight, reason)"
        " VALUES (:a, :b, :u, 0.8, '[]'::jsonb)"
    )
    await db_session.execute(insert, edge)
    await db_session.commit()

    with pytest.raises(IntegrityError):
        await db_session.execute(insert, {**edge, "a": high, "b": low})
    await db_session.rollback()

    await db_session.execute(sa.delete(ClothingItem).where(ClothingItem.id == low))
    await db_session.commit()
    left = await db_session.scalar(sa.text("SELECT count(*) FROM item_graph_edges"))
    assert left == 0
