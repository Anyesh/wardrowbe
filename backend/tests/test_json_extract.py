import pytest

from app.utils.json_extract import extract_json


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('{"a": 1}', {"a": 1}),
        ('  \n{"a": 1}\n ', {"a": 1}),
        ("[1, 2]", [1, 2]),
        ('Here you go:\n```json\n{"a": 1}\n```\nEnjoy!', {"a": 1}),
        ('```\n{"a": 1}\n```', {"a": 1}),
        ('Sure, {"a": 1} is the answer.', {"a": 1}),
        ('Look {here} and {there}: {"a": 1}', {"a": 1}),
        ('{"a": "closing } inside a string"} trailing {', {"a": "closing } inside a string"}),
        ('Note [see list]: [{"a": 1}]', [{"a": 1}]),
        ('```json\n{not json}\n```\n```json\n{"a": 1}\n```', {"a": 1}),
        ('{"a": 1, // why\n "b": /* two */ 2}', {"a": 1, "b": 2}),
        ('prefix {"a": {"b": [1, {"c": 2}]}} suffix', {"a": {"b": [1, {"c": 2}]}}),
    ],
)
def test_finds_the_json_in_a_reply(reply, expected):
    assert extract_json(reply) == expected


@pytest.mark.parametrize(
    "reply", ["", "no json here", "{unbalanced", '"just a string"', "42", "null", "{only prose}"]
)
def test_returns_none_without_a_json_object_or_array(reply):
    assert extract_json(reply) is None


@pytest.mark.parametrize(
    "reply",
    [
        '{"outfits": [{"items": [1, 2]}, {"items": [3, ',
        '[{"items": [1, 2], "reasoning": "long',
        '{"a": [1, 2],}',
        'Sure {"a": {"b": 1,}} done',
    ],
)
def test_a_broken_reply_does_not_yield_a_fragment(reply):
    assert extract_json(reply) is None


def test_a_comment_after_prose_is_tolerated_in_the_embedded_object():
    reply = 'Sure:\n{"a": [1, 2], // note\n "b": 3}'
    assert extract_json(reply) == {"a": [1, 2], "b": 3}


def test_openers_limit_which_values_are_taken_from_prose():
    reply = 'Items [1, 2] and {"a": 1}'
    assert extract_json(reply, openers="{") == {"a": 1}
    assert extract_json(reply, openers="[") == [1, 2]


def test_a_comment_marker_inside_a_string_survives_when_the_reply_is_plain_json():
    assert extract_json('{"url": "https://example.com/a"}') == {"url": "https://example.com/a"}
