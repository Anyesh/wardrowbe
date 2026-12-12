from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import select, update

from app.models.item import ClothingItem
from app.models.learning import OutfitPerformance
from app.models.outfit import Outfit, OutfitItem, OutfitSource, OutfitStatus, UserFeedback
from app.services.learning_service import LearningService, slot_composition


@pytest.mark.parametrize("shoes", ["sneakers", "heels"])
def test_every_wearable_type_lands_in_its_slot(shoes):
    result = slot_composition(["polo", "jeans", shoes, "blazer", "socks", "tie"])
    assert result == {
        "top": "polo",
        "bottom": "jeans",
        "shoes": shoes,
        "outerwear": "blazer",
        "socks": "socks",
        "neckwear": "tie",
    }


def test_hoodie_and_tank_top_are_not_dropped():
    assert slot_composition(["Hoodie", "tank-top"]) == {"mid_layer": "hoodie", "top": "tank-top"}


def test_layers_dresses_and_suits_are_recorded_under_their_role():
    result = slot_composition(["dress", "cardigan", "suit"])
    assert result == {"full_body": "dress", "mid_layer": "cardigan", "suit": "suit"}


def test_non_types_and_accessories_are_ignored():
    assert slot_composition(["loafers", "unknown", None, "hat", "bag"]) == {}


def test_a_sweater_over_a_tee_keeps_both():
    assert slot_composition(["t-shirt", "sweater"]) == {"top": "t-shirt", "layered_top": "sweater"}


@pytest.mark.asyncio
async def test_recomputing_an_outfit_replaces_its_stored_composition(db_session, test_user):
    user_id = test_user.id
    outfit_id = uuid4()
    outfit = Outfit(
        id=outfit_id,
        user_id=user_id,
        occasion="casual",
        scheduled_for=date(2026, 3, 1),
        status=OutfitStatus.accepted,
        source=OutfitSource.on_demand,
    )
    db_session.add(outfit)
    for position, (item_type, color) in enumerate([("t-shirt", "white"), ("sweater", "navy")]):
        item = ClothingItem(
            id=uuid4(), user_id=user_id, type=item_type, image_path="t.jpg", primary_color=color
        )
        db_session.add(item)
        await db_session.flush()
        db_session.add(OutfitItem(outfit_id=outfit_id, item_id=item.id, position=position))
    db_session.add(UserFeedback(outfit_id=outfit_id, accepted=True, rating=5))
    await db_session.commit()

    service = LearningService(db_session)
    await service.process_feedback(outfit_id, user_id)
    await db_session.execute(
        update(OutfitPerformance)
        .where(OutfitPerformance.outfit_id == outfit_id)
        .values(item_composition={"top": "sweater"}, color_composition={"primary_colors": []})
    )
    await db_session.commit()

    await service.process_feedback(outfit_id, user_id)

    db_session.expire_all()
    performance = await db_session.scalar(
        select(OutfitPerformance).where(OutfitPerformance.outfit_id == outfit_id)
    )
    assert performance.item_composition == {"top": "t-shirt", "layered_top": "sweater"}
    assert sorted(performance.color_composition["primary_colors"]) == ["navy", "white"]
