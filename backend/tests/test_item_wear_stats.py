from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.item_service import ItemService


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "today, months",
    [
        (date(2027, 3, 1), ["2026-10", "2026-11", "2026-12", "2027-01", "2027-02", "2027-03"]),
        (date(2026, 12, 31), ["2026-07", "2026-08", "2026-09", "2026-10", "2026-11", "2026-12"]),
    ],
)
async def test_wear_by_month_has_the_last_six_months(today, months):
    history = [
        SimpleNamespace(worn_at=date.fromisoformat(f"{month}-01"), occasion=None)
        for month in months
    ]
    db = AsyncMock()
    db.execute.return_value = MagicMock()
    db.execute.return_value.scalars.return_value.all.return_value = history
    item = SimpleNamespace(id=1, last_worn_at=None, wear_count=6)

    stats = await ItemService(db).get_wear_stats(item, today)

    assert stats["wear_by_month"] == dict.fromkeys(months, 1)
