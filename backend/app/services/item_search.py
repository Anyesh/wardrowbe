import re

from sqlalchemy import ColumnElement, func, or_

from app.models.item import ClothingItem
from app.utils.garment_vocabulary import TYPES

_PLURAL_ENDING = re.compile(r"(?<=ss|sh|ch)es$|(?<=[xz])es$|(?<=[^s])s$", re.IGNORECASE)
# Chinese and Japanese put no space between words, so any character there can end one.
_WORD_START = r"(?:\m|[\u3040-\u30ff\u3400-\u9fff])"
_MATCHED_ANYWHERE = (ClothingItem.name, ClothingItem.brand, ClothingItem.type, ClothingItem.notes)
_MATCHED_BY_WORD = func.lower(
    func.concat_ws(
        " ",
        *_MATCHED_ANYWHERE,
        ClothingItem.subtype,
        ClothingItem.primary_color,
        func.array_to_string(ClothingItem.colors, " "),
        ClothingItem.pattern,
        ClothingItem.material,
        func.array_to_string(ClothingItem.style, " "),
        ClothingItem.formality,
        func.array_to_string(ClothingItem.season, " "),
        ClothingItem.tags["fit"].astext,
        ClothingItem.ai_description,
    )
)


def _singular(word: str) -> str:
    # "shorts" and "tights" are garments of their own, not several of a "short" or a "tight".
    if len(word) <= 3 or word.lower() in TYPES:
        return word
    return _PLURAL_ENDING.sub("", word)


def _matches_word(word: str) -> ColumnElement[bool]:
    term = _singular(word)
    pattern = _WORD_START + re.escape(term).replace(r"\-", r"[-\s]")
    if term.lower() in TYPES:
        # Descriptions often say "suitable" or "tied", which are not a suit or a tie.
        pattern += "(?:e?s)?(?![a-z])"
    return or_(
        *(column.icontains(word, autoescape=True) for column in _MATCHED_ANYWHERE),
        _MATCHED_BY_WORD.regexp_match(func.lower(pattern)),
    )


def search_clauses(search: str) -> list[ColumnElement[bool]]:
    return [_matches_word(word) for word in search.split()]
