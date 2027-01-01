"""Finds which items and outfits of a backup an account already has, to add only the others."""

import zlib
from collections import Counter, defaultdict
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.models import ClothingItem, ItemPairScore, Outfit, OutfitItem
from app.services.backup_service import read_photo
from app.services.object_store import ObjectStore

Row = Mapping[str, Any]
Tables = Mapping[str, list[dict[str, Any]]]
# Length and CRC-32 of a file. The archive's index holds both, so its photos need not be read.
Fingerprint = tuple[int, int]


@dataclass(frozen=True)
class MergePlan:
    """What to insert, and which rows of the account stand in for the ones that are skipped."""

    tables: dict[str, list[dict[str, Any]]]
    present: dict[str, dict[UUID, UUID]]

    @property
    def new_items(self) -> int:
        return len(self.tables[ClothingItem.__tablename__])

    @property
    def new_outfits(self) -> int:
        return len(self.tables[Outfit.__tablename__])


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _moment(value: Any) -> datetime | None:
    try:
        moment = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else None


def _pair_up(
    incoming: Mapping[UUID, Sequence[Hashable | None]],
    existing: Mapping[UUID, Sequence[Hashable | None]],
) -> dict[UUID, UUID]:
    """Match each incoming row with at most one existing row, trying the keys from left to right.

    The last key is the weakest, so it only counts when a single row on each side has it.
    """
    pairs: dict[UUID, UUID] = {}
    free = dict(existing)
    stages = len(next(iter(incoming.values()), ()))
    for stage in range(stages):
        left = {row: keys[stage] for row, keys in incoming.items() if row not in pairs}
        candidates: dict[Hashable, list[UUID]] = defaultdict(list)
        for row, keys in free.items():
            if keys[stage] is not None:
                candidates[keys[stage]].append(row)
        repeated = Counter(left.values())
        for row, key in left.items():
            matches = candidates.get(key) if key is not None else None
            if not matches:
                continue
            if stage == stages - 1 and (repeated[key] > 1 or len(matches) > 1):
                continue
            pairs[row] = matches.pop(0)
            del free[pairs[row]]
    return pairs


def _fingerprints(store: ObjectStore, paths: Mapping[UUID, str]) -> dict[UUID, Fingerprint]:
    prints = {}
    for item_id, path in paths.items():
        photo = read_photo(store, path)
        if photo is not None:
            prints[item_id] = len(photo), zlib.crc32(photo)
    return prints


async def _present_items(
    db: AsyncSession,
    user_id: UUID,
    items: Mapping[UUID, Row],
    photos: Mapping[str, Fingerprint],
    store: ObjectStore,
) -> dict[UUID, UUID]:
    current = {
        row.id: row
        for row in await db.execute(
            select(
                ClothingItem.id,
                ClothingItem.created_at,
                ClothingItem.image_path,
                ClothingItem.image_hash,
            ).where(ClothingItem.user_id == user_id)
        )
    }
    same_id = {item: item for item in items if item in current}
    others = {item: row for item, row in items.items() if item not in same_id}
    # Every photo read may be a request to a remote store. The perceptual hash kept with each item
    # is equal for equal photos, so only those that share one have to be compared.
    hashes = [row.get("image_hash") for row in others.values()]
    shared = {value for value in hashes if value is None or isinstance(value, str)}
    unmatched = {item: row for item, row in current.items() if item not in same_id}
    stored = await run_in_threadpool(
        _fingerprints,
        store,
        {item: row.image_path for item, row in unmatched.items() if row.image_hash in shared},
    )
    return same_id | _pair_up(
        {
            item: (photos.get(row.get("image_path") or ""), _moment(row.get("created_at")))
            for item, row in others.items()
        },
        {item: (stored.get(item), row.created_at) for item, row in unmatched.items()},
    )


def _ids(rows: list[dict[str, Any]]) -> dict[UUID, Row]:
    return {row_id: row for row in rows if (row_id := _uuid(row.get("id")))}


async def plan_merge(
    db: AsyncSession,
    user_id: UUID,
    tables: Tables,
    photos: Mapping[str, Fingerprint],
    store: ObjectStore,
) -> MergePlan:
    """Split the backup into what the account has and what it lacks.

    Ids only match in the account the backup was made from, since a restore gives new ones. Photos
    and creation times survive a restore, so they recognize an item there too. Whatever the account
    already has is left as it is, even where the backup differs.
    """
    items = _ids(tables[ClothingItem.__tablename__])
    present_items = await _present_items(db, user_id, items, photos, store)

    outfits = _ids(tables[Outfit.__tablename__])
    worn_together: dict[UUID, set[UUID]] = defaultdict(set)
    for row in tables[OutfitItem.__tablename__]:
        outfit, item = _uuid(row.get("outfit_id")), _uuid(row.get("item_id"))
        if outfit and item:
            worn_together[outfit].add(present_items.get(item, item))
    current_outfits = (
        await db.execute(select(Outfit.id, Outfit.created_at).where(Outfit.user_id == user_id))
    ).all()
    current_together: dict[UUID, set[UUID]] = defaultdict(set)
    for outfit, item in await db.execute(
        select(OutfitItem.outfit_id, OutfitItem.item_id)
        .join(Outfit, Outfit.id == OutfitItem.outfit_id)
        .where(Outfit.user_id == user_id)
    ):
        current_together[outfit].add(item)

    def outfit_keys(outfit: UUID, created: datetime | None, together: Mapping[UUID, set[UUID]]):
        # Outfits generated in one go share their creation time and differ in their items.
        exact = (created, frozenset(together.get(outfit, ()))) if created else None
        return outfit, exact, created

    present_outfits = _pair_up(
        {
            outfit: outfit_keys(outfit, _moment(row.get("created_at")), worn_together)
            for outfit, row in outfits.items()
        },
        {row.id: outfit_keys(row.id, row.created_at, current_together) for row in current_outfits},
    )

    current_pairs = {
        frozenset(pair)
        for pair in await db.execute(
            select(ItemPairScore.item1_id, ItemPairScore.item2_id).where(
                ItemPairScore.user_id == user_id
            )
        )
    }

    def is_new_pair(row: Row) -> bool:
        ids = (_uuid(row.get("item1_id")), _uuid(row.get("item2_id")))
        return frozenset(present_items.get(item, item) for item in ids) not in current_pairs

    def lacks(row: Row, column: str, present: Mapping[UUID, UUID]) -> bool:
        return _uuid(row.get(column)) not in present

    # Preferences, schedules and what was learned describe the account, not its clothes, and the
    # account has its own, so those tables stay empty.
    kept: dict[str, list[dict[str, Any]]] = {name: [] for name in tables}
    for name, column, present in (
        ("clothing_items", "id", present_items),
        ("item_images", "item_id", present_items),
        ("wash_history", "item_id", present_items),
        ("item_history", "item_id", present_items),
        ("outfits", "id", present_outfits),
        ("outfit_items", "outfit_id", present_outfits),
        ("user_feedback", "outfit_id", present_outfits),
        ("outfit_performances", "outfit_id", present_outfits),
    ):
        kept[name] = [row for row in tables[name] if lacks(row, column, present)]
    kept["item_pair_scores"] = [row for row in tables["item_pair_scores"] if is_new_pair(row)]
    # Marks an upload as already received, and the account may have received the same one.
    kept["clothing_items"] = [{**row, "upload_key": None} for row in kept["clothing_items"]]
    return MergePlan(kept, {"clothing_items": present_items, "outfits": present_outfits})
