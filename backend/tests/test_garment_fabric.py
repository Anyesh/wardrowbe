import json

import pytest

from app.services.ai_service import AIService
from app.services.item_scorer import (
    COOL_MATERIALS,
    HEAVY_LAYER_MATERIALS,
    WARM_MATERIALS,
    _temp_bucket_score,
)
from app.utils.garment_vocabulary import MATERIAL_WEIGHTS, MATERIALS, WEIGHTS


def test_fabric_tables_use_the_vocabulary():
    assert set(MATERIAL_WEIGHTS) <= set(MATERIALS)
    assert set(MATERIAL_WEIGHTS.values()) <= set(WEIGHTS)
    assert WARM_MATERIALS | COOL_MATERIALS | HEAVY_LAYER_MATERIALS <= set(MATERIALS)
    assert not WARM_MATERIALS & COOL_MATERIALS


@pytest.mark.parametrize(
    ("type_", "material", "said", "stored"),
    [
        ("sweater", "wool", "light", "light"),
        ("pants", "corduroy", None, "heavy"),
        ("pants", None, None, None),
        ("tie", "silk", None, None),
        ("bag", "canvas", "medium", None),
    ],
)
def test_the_usual_weight_only_fills_in_for_a_garment_the_ai_did_not_weigh(
    type_, material, said, stored
):
    answer = json.dumps({"type": type_, "material": material, "weight": said})
    assert AIService()._parse_tags_from_response(answer).weight == stored


def test_weight_and_sleeves_outside_the_vocabulary_are_dropped():
    answer = json.dumps({"type": "shirt", "weight": "feathery", "sleeve": "long"})
    tags = AIService()._parse_tags_from_response(answer)
    assert (tags.weight, tags.sleeve) == (None, "long")


@pytest.mark.parametrize("material", sorted(WARM_MATERIALS | {"knit"}))
def test_tights_in_a_warm_fabric_are_out_of_place_on_a_hot_day(material):
    assert _temp_bucket_score("tights", "", material, [], 32.0, 10.0, 25.0) < 0.1
