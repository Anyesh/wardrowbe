import json
import re
from collections.abc import Iterator

_FENCED_BLOCK = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```")
_LINE_COMMENT = re.compile(r"//[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*[\s\S]*?\*/")


def _strip_comments(text: str) -> str:
    return _BLOCK_COMMENT.sub("", _LINE_COMMENT.sub("", text))


def _is_container(value: object) -> bool:
    return isinstance(value, dict | list)


def _loads(text: str) -> Iterator[object]:
    for candidate in (text, _strip_comments(text)):
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if _is_container(value):
            yield value
            return


def _embedded_values(text: str, openers: str) -> Iterator[object]:
    decoder = json.JSONDecoder()
    for start, char in enumerate(text):
        if char not in openers:
            continue
        try:
            value, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            continue
        if _is_container(value):
            yield value


def extract_json(text: str, *, openers: str = "{[") -> object | None:
    """Return the first JSON object or array in a model reply, or None when there is none.

    Tries the whole reply, then each fenced block, then every position where one of
    `openers` starts a value that parses, so braces or brackets in surrounding prose and
    inside strings do not hide the answer. `//` and `/* */` comments are tolerated.
    """
    stripped = text.strip()
    candidates = [stripped, *(m.group(1) for m in _FENCED_BLOCK.finditer(text))]
    for candidate in candidates:
        for value in _loads(candidate):
            return value
    for source in (text, _strip_comments(text)):
        for value in _embedded_values(source, openers):
            return value
    return None
