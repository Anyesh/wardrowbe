"""Belts, scarves, hats, watches and jewelry can be part of a suggested outfit."""

import json
import re
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.item import ClothingItem, ItemStatus
from app.services.recommendation_service import RecommendationService
from app.services.weather_service import WeatherData

# Jewelry has no type of its own: it is an "accessories" item with a subtype.
ACCESSORIES = [
    ("belt", None),
    ("scarf", None),
    ("hat", None),
    ("watch", None),
    ("accessories", "necklace"),
]


def _item(user, kind, subtype=None) -> ClothingItem:
    return ClothingItem(
        user_id=user.id,
        type=kind,
        subtype=subtype,
        image_path=f"{kind}.jpg",
        status=ItemStatus.ready,
        primary_color="brown",
        tags={},
    )


def _prompt_number(prompt: str, label: str) -> int:
    """The number the prompt lists an item under."""
    match = re.search(rf"^\W*(\d+)\W+{re.escape(label)}(?!\w)", prompt, re.MULTILINE)
    assert match, f"{label} is not offered to the AI"
    return int(match.group(1))


@pytest.mark.parametrize("single_outfit", [True, False], ids=["single", "options"])
async def test_accessories_are_offered_to_the_ai_and_kept_in_the_outfit(
    db_session, test_user, single_outfit
):
    accessories = [_item(test_user, kind, subtype) for kind, subtype in ACCESSORIES]
    clothes = [_item(test_user, kind) for kind in ("shirt", "pants", "shoes")]
    db_session.add_all(accessories + clothes)
    await db_session.commit()
    await db_session.refresh(test_user, ["preferences"])

    labels = [f"{sub} ({kind})" if sub else kind for kind, sub in ACCESSORIES]

    async def generate(prompt, *args, **kwargs):
        picks = [_prompt_number(prompt, label) for label in ["shirt", "pants", "shoes", *labels]]
        outfit = {"items": picks, "headline": "Everything on"}
        answer = outfit if single_outfit else {"outfits": [outfit]}
        return MagicMock(content=json.dumps(answer), model="m", endpoint="e")

    weather = WeatherData(
        temperature=8,
        feels_like=6,
        humidity=50,
        precipitation_chance=0,
        precipitation_mm=0,
        wind_speed=5,
        condition="clear",
        condition_code=0,
        is_day=True,
        uv_index=1,
        timestamp=datetime.now(UTC),
    )
    ai = MagicMock(generate_text=AsyncMock(side_effect=generate))
    with (
        patch("app.services.recommendation_service.AIService", return_value=ai),
        patch("app.services.recommendation_service.pop_suggestion", AsyncMock(return_value=None)),
        patch("app.services.recommendation_service.push_suggestions", AsyncMock()),
    ):
        outfit = await RecommendationService(db_session).generate_recommendation(
            user=test_user,
            occasion="casual",
            weather_override=weather,
            single_outfit=single_outfit,
        )

    assert {i.item_id for i in outfit.items} == {i.id for i in accessories + clothes}
