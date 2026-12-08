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


def _span_end(text: str, start: int) -> int | None:
    depth = 0
    in_string = False
    escaped = False
    for position in range(start, len(text)):
        char = text[position]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return position + 1
    return None


def _embedded_values(text: str, openers: str) -> Iterator[object]:
    position = 0
    while position < len(text):
        if text[position] not in openers:
            position += 1
            continue
        end = _span_end(text, position)
        if end is None:
            return
        yield from _loads(text[position:end])
        position = end


def extract_json(text: str, *, openers: str = "{[") -> object | None:
    """Return the first JSON object or array in a model reply, or None when there is none.

    Tries the whole reply, then each fenced block, then every position where one of
    `openers` starts a balanced span that parses, so braces or brackets in surrounding
    prose and inside strings do not hide the answer. A span that fails to parse or never
    closes (a truncated reply) is not searched for smaller values, because those would be
    fragments of a broken answer. `//` and `/* */` comments are tolerated.
    """
    stripped = text.strip()
    candidates = [stripped, *(m.group(1) for m in _FENCED_BLOCK.finditer(text))]
    for candidate in candidates:
        for value in _loads(candidate):
            return value
    for value in _embedded_values(text, openers):
        return value
    return None
