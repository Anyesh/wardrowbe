"""Reads the vision model's answer to "which of these photos show the same garment".

The answer is only a suggestion the person confirms, so everything here is about never losing a
photo: whatever the model writes, every photo ends up in exactly one group. Nothing here touches
the network or the database.
"""

from app.services.garment_detector import json_values

# One main photo plus the extra ones an item can hold (MAX_ADDITIONAL_IMAGES in api/items.py).
MAX_PHOTOS_PER_ITEM = 5
MAX_GROUPING_PHOTOS = 20


def _photo_index(value: object, count: int) -> int | None:
    if isinstance(value, str) and value.strip().isdecimal():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= count:
        return None
    return value - 1


def _claimed(raw_groups: list, count: int) -> list[list[int]]:
    """The model's groups as photo positions, each photo kept only where it appears first."""
    seen: set[int] = set()
    groups = []
    for raw in raw_groups:
        members = []
        for value in raw if isinstance(raw, list) else [raw]:
            index = _photo_index(value, count)
            if index is not None and index not in seen:
                seen.add(index)
                members.append(index)
        if members:
            groups.append(members)
    return groups


def parse_groups(response_text: str, count: int) -> list[list[int]] | None:
    """Photo positions per garment, main photo first and in upload order; None if unreadable."""
    for value in reversed(json_values(response_text)):
        raw_groups = value.get("groups") if isinstance(value, dict) else None
        groups = _claimed(raw_groups, count) if isinstance(raw_groups, list) else []
        if groups:
            break
    else:
        return None

    fitting = [group[:MAX_PHOTOS_PER_ITEM] for group in groups]
    placed = {index for group in fitting for index in group}
    alone = [[index] for index in range(count) if index not in placed]
    return sorted(fitting + alone, key=min)
