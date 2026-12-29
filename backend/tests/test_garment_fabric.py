import json

import pytest

from app.services.ai_service import AIService
from app.services.item_scorer import COOL_MATERIALS, HEAVY_LAYER_MATERIALS, WARM_MATERIALS
from app.utils.garment_vocabulary import MATERIAL_WEIGHTS, MATERIALS, WEIGHTS


def test_fabric_tables_use_the_vocabulary():
    assert set(MATERIAL_WEIGHTS) <= set(MATERIALS)
    assert set(MATERIAL_WEIGHTS.values()) <= set(WEIGHTS)
    assert WARM_MATERIALS | COOL_MATERIALS | HEAVY_LAYER_MATERIALS <= set(MATERIALS)
    assert not WARM_MATERIALS & COOL_MATERIALS


@pytest.mark.parametrize(
    ("material", "said", "stored"),
    [
        ("tropical-wool", "medium", "light"),
        ("corduroy", None, "heavy"),
        ("denim", "light", "light"),
    ],
)
def test_a_seasonal_fabric_decides_its_own_weight(material, said, stored):
    answer = json.dumps({"type": "pants", "material": material, "weight": said})
    assert AIService()._parse_tags_from_response(answer).weight == stored


def test_weight_and_sleeves_outside_the_vocabulary_are_dropped():
    answer = json.dumps({"type": "shirt", "weight": "feathery", "sleeve": "long"})
    tags = AIService()._parse_tags_from_response(answer)
    assert (tags.weight, tags.sleeve) == (None, "long")
