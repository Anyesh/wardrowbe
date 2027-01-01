from datetime import date
from random import Random
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from httpx import Request, Response

from app.models.item import ClothingItem
from app.services.ai_service import AIService, TextGenerationResult
from app.services.item_scorer import MAX_ACCESSORIES, TOP_N, _weather_score, score_items
from app.services.recommendation_service import (
    RecommendationService,
    format_outerwear_text,
    order_options,
)
from app.services.weather_service import WeatherData
from app.utils.garment_vocabulary import ITEM_ROLE, MATERIALS
from app.utils.outfit_style import STATEMENT_FABRICS, outfit_conflicts, outfit_doubts

HEAVY, LIGHT, MEDIUM = {"weight": "heavy"}, {"weight": "light"}, {"weight": "medium"}
CORDUROY = {"weight": "heavy", "material": "corduroy"}


@pytest.mark.parametrize(
    "pieces",
    [
        [("shirt", CORDUROY), ("pants", CORDUROY)],
        [("t-shirt", LIGHT), ("pants", HEAVY)],
        [("shirt", HEAVY), ("pants", LIGHT)],
        [("sweater", HEAVY), ("pants", MEDIUM), ("blazer", LIGHT)],
        [("polo", LIGHT), ("pants", LIGHT), ("boots", {})],
        [("t-shirt", {}), ("cardigan", MEDIUM), ("blazer", LIGHT), ("jeans", MEDIUM)],
    ],
    ids=[
        "corduroy-twice",
        "tee-corduroy",
        "heavy-shirt-linen",
        "summer-blazer",
        "summer-boots",
        "blazer-on-knit",
    ],
)
def test_clashing_fabrics_are_reported(pieces):
    assert outfit_conflicts(pieces)


@pytest.mark.parametrize(
    "pieces",
    [
        [("t-shirt", LIGHT), ("jeans", MEDIUM), ("jacket", HEAVY), ("boots", {})],
        [("t-shirt", LIGHT), ("sweater", HEAVY), ("pants", HEAVY)],
        [("shirt", {}), ("pants", HEAVY)],
        [("shirt", CORDUROY), ("jeans", MEDIUM), ("bag", LIGHT)],
        [],
    ],
    ids=["tee-under-jacket", "tee-under-jumper", "unknown-fabric", "one-corduroy", "empty"],
)
def test_ordinary_outfits_pass(pieces):
    assert outfit_conflicts(pieces) == []


def test_statement_fabrics_use_the_vocabulary():
    assert set(STATEMENT_FABRICS) <= set(MATERIALS)


def _item(type_: str, **kwargs) -> ClothingItem:
    kwargs.setdefault("tags", {})
    return ClothingItem(id=uuid4(), type=type_, wear_count=0, formality="casual", **kwargs)


def _weather(temperature: float, *, coolest: float | None = None, rain: int = 0) -> WeatherData:
    return WeatherData(
        temperature=temperature,
        feels_like=temperature,
        window_min=coolest,
        window_max=None if coolest is None else temperature,
        humidity=50,
        precipitation_chance=rain,
        precipitation_mm=0,
        wind_speed=0,
        condition="cloudy",
        condition_code=3,
        is_day=True,
        uv_index=0,
        timestamp=None,
    )


def _score(items, temperature=18.0, rotation=None, occasion="casual", chosen=None):
    return score_items(
        items, _weather(temperature), occasion, None, date(2026, 12, 22), "winter", None, {}, {},
        mandatory_item_ids=chosen, rotation=rotation,
    )  # fmt: skip


def test_a_crowded_category_does_not_push_out_layers_and_shoes():
    items = [_item("shirt") for _ in range(100)]
    items += [
        _item(type_, season=["summer"])
        for type_, n in (("jacket", 7), ("cardigan", 6), ("sneakers", 8), ("pants", 14))
        for _ in range(n)
    ]
    kept = _score(items)
    roles = [ITEM_ROLE[s.item.type] for s in kept]
    assert len(kept) == TOP_N
    assert (roles.count("outer_layer"), roles.count("mid_layer")) == (7, 6)
    assert (roles.count("footwear"), roles.count("bottom")) == (8, 14)


def test_a_hot_day_keeps_no_places_for_layers():
    items = [_item(t) for t in ("t-shirt", "coat", "cardigan") for _ in range(70)]
    kept = _score(items, temperature=34.0)
    assert {ITEM_ROLE[s.item.type] for s in kept} == {"base_top"}


def test_dresses_and_suits_keep_places_beside_many_separates():
    items = [_item("shirt") for _ in range(100)]
    items += [_item("dress", season=["summer"]) for _ in range(6)]
    items += [_item("suit", season=["summer"]) for _ in range(2)]
    roles = [ITEM_ROLE[s.item.type] for s in _score(items)]
    assert (roles.count("full_body"), roles.count("suit")) == (6, 2)


@pytest.mark.parametrize("garments", [50, 200])
def test_a_few_bags_close_the_list_however_large_the_wardrobe(garments):
    kept = _score([_item("bag") for _ in range(10)] + [_item("shirt") for _ in range(garments)])
    assert len(kept) <= TOP_N
    assert [s.item.type for s in kept[-MAX_ACCESSORIES:]] == ["bag"] * MAX_ACCESSORIES
    assert sum(s.item.type == "bag" for s in kept) == MAX_ACCESSORIES


def test_a_backpack_is_not_offered_for_dinner_unless_it_was_chosen():
    backpack, clutch = _item("bag", subtype="backpack"), _item("bag", subtype="clutch")
    items = [backpack, clutch, *(_item("shirt") for _ in range(60))]

    def bags(**kwargs):
        return {s.item.id for s in _score(items, **kwargs) if s.item.type == "bag"}

    assert bags(occasion="dinner") == {clutch.id}
    assert bags(occasion="office") == {backpack.id, clutch.id}
    assert bags(occasion="dinner", chosen={backpack.id}) == {backpack.id, clutch.id}


def test_a_small_wardrobe_is_not_offered_a_backpack_for_dinner_either():
    backpack, clutch = _item("bag", subtype="Backpack"), _item("bag", subtype="clutch")
    items = [backpack, clutch, *(_item("shirt") for _ in range(10))]
    assert backpack.id not in {s.item.id for s in _score(items, occasion="dinner")}
    assert len(_score(items, occasion="office")) == len(items)
    assert len(_score(items, occasion="dinner", chosen={backpack.id})) == len(items)


def test_rotation_varies_items_that_suit_the_day_equally():
    items = [_item("shirt") for _ in range(60)]
    orders = {tuple(s.item.id for s in _score(items, rotation=Random(n))) for n in range(3)}
    assert len(orders) == 3


async def test_a_malformed_answer_is_asked_for_again():
    ai = AsyncMock()
    ai.generate_text.side_effect = [
        TextGenerationResult(content='{"outfits": [{"items": [1', model="m", endpoint="e"),
        TextGenerationResult(content='{"outfits": [{"items": [1]}]}', model="m", endpoint="e"),
    ]
    service = RecommendationService(AsyncMock())
    _, parsed = await service._generate_parsed(ai, "p", service._parse_multi_outfit_response)
    assert parsed == [{"items": [1]}]
    assert ai.generate_text.await_count == 2


async def test_two_malformed_answers_still_fail():
    ai = AsyncMock()
    ai.generate_text.return_value = TextGenerationResult(content="{", model="m", endpoint="e")
    service = RecommendationService(AsyncMock())
    with pytest.raises(ValueError):
        await service._generate_parsed(ai, "p", service._parse_multi_outfit_response)
    assert ai.generate_text.await_count == 2


async def test_an_answer_cut_off_at_the_token_limit_is_not_asked_for_again():
    ai = AsyncMock()
    ai.generate_text.return_value = TextGenerationResult(
        content='{"outfits": [{"items": [1', model="m", endpoint="e", truncated=True
    )
    service = RecommendationService(AsyncMock())
    with pytest.raises(ValueError):
        await service._generate_parsed(ai, "p", service._parse_multi_outfit_response)
    assert ai.generate_text.await_count == 1


@pytest.mark.parametrize(("finish_reason", "truncated"), [("length", True), ("stop", False)])
async def test_a_partial_answer_is_marked_as_cut_off(finish_reason, truncated):
    response = Response(
        200,
        json={
            "model": "m",
            "choices": [{"message": {"content": '{"outfits": ['}, "finish_reason": finish_reason}],
        },
        request=Request("POST", "http://ai.test/v1/chat/completions"),
    )
    with patch("httpx.AsyncClient.post", return_value=response):
        result = await AIService().generate_text("p", return_metadata=True)
    assert result.truncated is truncated


def test_a_matching_set_is_not_two_patterns():
    pinstripe = {"pattern": "striped", "primary_color": "black", "material": "wool"}
    assert not outfit_conflicts([("vest", pinstripe), ("pants", pinstripe)])
    assert outfit_conflicts([("vest", pinstripe), ("pants", {**pinstripe, "primary_color": "red"})])
    assert outfit_conflicts([("vest", pinstripe), ("pants", {**pinstripe, "material": "cotton"})])


def test_two_patterns_clash_but_a_patterned_shoe_does_not_count():
    plaid = {"pattern": "plaid"}
    assert outfit_conflicts([("jacket", plaid), ("shirt", {"pattern": "solid"}), ("pants", plaid)])
    assert not outfit_conflicts([("jacket", plaid), ("jeans", {}), ("sneakers", plaid)])


@pytest.mark.parametrize(("fit", "doubtful"), [("relaxed", True), ("slim", False), (None, False)])
def test_boots_under_loose_trousers_are_doubtful(fit, doubtful):
    assert bool(outfit_doubts([("pants", {"fit": fit}), ("boots", {})])) is doubtful


@pytest.mark.parametrize(
    ("bottom", "subtype", "doubtful"),
    [
        ("jeans", "ankle", True),
        ("pants", "Chelsea boots", True),
        ("pants", "knee-high", False),
        ("jeans", "rain", False),
        ("skirt", "ankle", False),
        ("shorts", "ankle", False),
    ],
)
def test_only_short_boots_under_trousers_are_doubtful(bottom, subtype, doubtful):
    pieces = [(bottom, {"fit": "relaxed"}), ("boots", {"subtype": subtype})]
    assert bool(outfit_doubts(pieces)) is doubtful


def test_options_with_fresh_shoes_and_no_doubts_come_first():
    boots, sneakers, loose, slim, jeans = (uuid4() for _ in range(5))
    types = {boots: "boots", sneakers: "sneakers", loose: "pants", slim: "pants", jeans: "jeans"}
    tags = {i: {} for i in types} | {loose: {"fit": "relaxed"}}
    doubtful, first = ({"n": 1}, [loose, boots]), ({"n": 2}, [slim, boots])
    repeat, fresh = ({"n": 3}, [slim, boots]), ({"n": 4}, [jeans, sneakers])
    ordered = order_options([doubtful, first, repeat, fresh], types, tags)
    assert [od["n"] for od, _ in ordered][:2] == [2, 4]
    assert len(ordered) == 4


@pytest.mark.parametrize("one_piece", ["dress", "suit"])
def test_one_dress_or_suit_does_not_fill_the_first_options(one_piece):
    worn, heels, flats, boots, shirt, jeans = (uuid4() for _ in range(6))
    types = {worn: one_piece, heels: "heels", flats: "flats", boots: "boots"}
    types |= {shirt: "shirt", jeans: "jeans"}
    looks = [[worn, heels], [shirt, jeans, heels], [worn, flats], [worn, boots]]
    ordered = order_options([({}, ids) for ids in looks], types, {i: {} for i in types})
    assert sum(worn in ids for _, ids in ordered[:2]) == 1


def test_a_clash_goes_last_but_is_never_dropped():
    shirt, plaid, tee, jeans = (uuid4() for _ in range(4))
    types = {shirt: "shirt", plaid: "pants", tee: "t-shirt", jeans: "jeans"}
    tags = {shirt: {"pattern": "plaid"}, plaid: {"pattern": "plaid"}, tee: {}, jeans: {}}
    clash, fine = ({"n": 1}, [shirt, plaid]), ({"n": 2}, [tee, jeans])
    assert [od["n"] for od, _ in order_options([clash, fine], types, tags)] == [2, 1]


@pytest.mark.parametrize(
    ("temperature", "expected"), [(8, "It is cold"), (15.5, ""), (19, "no parka"), (28, "no parka")]
)
def test_the_prompt_says_what_outerwear_the_day_needs(temperature, expected):
    text = format_outerwear_text(_weather(temperature), None)
    assert expected in text
    assert bool(text) is bool(expected)


@pytest.mark.parametrize("weather", [_weather(19, coolest=4), _weather(19, coolest=13)])
def test_a_mild_reading_does_not_rule_out_a_coat_when_part_of_the_day_is_cool(weather):
    assert "no parka" not in format_outerwear_text(weather, None)


def test_a_mild_day_with_rain_does_not_rule_out_outerwear():
    assert format_outerwear_text(_weather(18, rain=90), None) == ""


def test_outerwear_is_asked_for_only_when_the_wardrobe_has_it():
    assert "if the list has one" in format_outerwear_text(_weather(8), None)


def test_short_sleeves_rank_below_long_ones_in_the_cold():
    short = _item("t-shirt", tags={"sleeve": "short"})
    items = [short, *(_item("t-shirt", tags={"sleeve": "long"}) for _ in range(50))]
    assert _score(items, temperature=2.0)[-1].item is short


def test_the_weight_of_a_knit_decides_whether_it_is_warm():
    def score(weight, temperature):
        polo = _item("polo", material="knit", tags={"weight": weight})
        return _weather_score(polo, _weather(temperature), None)

    assert score("heavy", 2.0) > score("medium", 2.0) > score("light", 2.0)
    assert score("light", 32.0) > score("heavy", 32.0)


@pytest.mark.parametrize("type_", ["scarf", "hat", "accessories"])
def test_a_knitted_accessory_stays_warm_without_a_weight(type_):
    def score(material):
        return _weather_score(_item(type_, material=material), _weather(2.0), None)

    assert score("knit") == score("wool") > score("cotton")


def test_a_summer_and_a_winter_fabric_together_go_last():
    tee, corduroy, jeans, polo = (uuid4() for _ in range(4))
    types = {tee: "t-shirt", corduroy: "pants", jeans: "jeans", polo: "polo"}
    tags = {tee: LIGHT, corduroy: CORDUROY, jeans: MEDIUM, polo: LIGHT}
    clash, fine = ({"n": 1}, [tee, corduroy]), ({"n": 2}, [polo, jeans])
    assert [od["n"] for od, _ in order_options([clash, fine], types, tags)] == [2, 1]
