import json
import re
from pathlib import Path

_VOCABULARY_PATH = Path(__file__).parent.parent / "data" / "garment_vocabulary.json"
_DATA = json.loads(_VOCABULARY_PATH.read_text())

# Order matters because canonical_item_order sorts an outfit's items by their role's position here.
ROLES: tuple[str, ...] = tuple(_DATA["roles"])
TYPES: tuple[str, ...] = tuple(entry["value"] for entry in _DATA["types"])
ITEM_ROLE: dict[str, str] = {entry["value"]: entry["role"] for entry in _DATA["types"]}
# Layers that are commonly worn with nothing under them, so they dress the upper body alone.
WORN_ALONE_TYPES: frozenset[str] = frozenset(
    entry["value"] for entry in _DATA["types"] if entry.get("worn_alone")
)
# Tops that go over another top (a sweater over a tee) as well as being worn as the only top.
LAYERABLE_TOP_TYPES: frozenset[str] = frozenset(
    entry["value"] for entry in _DATA["types"] if entry.get("layerable")
)
# Suggestions rather than a closed set: subtype is free text, and the model may answer outside it.
SUBTYPES: dict[str, tuple[str, ...]] = {
    entry["value"]: tuple(entry["subtypes"]) for entry in _DATA["types"] if "subtypes" in entry
}
DEFAULT_WASH_INTERVALS: dict[str, int] = {
    entry["value"]: entry["wash_interval"] for entry in _DATA["types"]
}
MATERIALS: tuple[str, ...] = tuple(_DATA["materials"])
# Ordered from least to most formal; the scorer measures distance along this scale.
FORMALITY: tuple[str, ...] = tuple(_DATA["formality"])
PATTERNS: tuple[str, ...] = tuple(_DATA["patterns"])
STYLES: tuple[str, ...] = tuple(_DATA["styles"])
SEASONS: tuple[str, ...] = tuple(_DATA["seasons"])
FITS: tuple[str, ...] = tuple(_DATA["fits"])
OCCASIONS: tuple[str, ...] = tuple(entry["value"] for entry in _DATA["occasions"])
OCCASION_FORMALITY: dict[str, tuple[str, ...]] = {
    entry["value"]: tuple(entry["formality"]) for entry in _DATA["occasions"]
}
# Items store a shade (navy, sapphire); each shade belongs to one family (blues), the coarser
# grouping that preferences, learned scores and analytics compare on.
COLOR_FAMILIES: tuple[str, ...] = tuple(entry["value"] for entry in _DATA["color_families"])
COLORS: tuple[str, ...] = tuple(entry["value"] for entry in _DATA["colors"])
COLOR_FAMILY: dict[str, str] = {entry["value"]: entry["family"] for entry in _DATA["colors"]}
COLOR_ALIASES: dict[str, str] = dict(_DATA["color_aliases"])


# Zero-width space, word joiner and BOM are dropped so that a name made only of them reads as blank
# rather than as an invisible colour; ZWJ and ZWNJ stay because they shape scripts and emoji.
_ZERO_WIDTH = re.compile("[\u200b\u2060\ufeff]")

# Unicode White_Space spelled out rather than \s, because migrations 952169051179 and 6c1e8f2a9d47
# and frontend/lib/colors.ts use this same class and must agree on tabs, NBSP and ideographic spaces.
_WHITESPACE_RUN = re.compile(
    r"[\t\n\v\f\r \u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+"
)


def _color_key(name: str) -> str:
    return _WHITESPACE_RUN.sub(" ", _ZERO_WIDTH.sub("", name)).strip(" ").lower()


# "Light Blue" from a free-text client or an old row means the stored "light-blue", so a name is
# also tried with its spaces turned into hyphens.
def normalize_color(name: str) -> str | None:
    key = _color_key(name)
    for candidate in (key, key.replace(" ", "-")):
        if candidate in COLORS:
            return candidate
        if candidate in COLOR_ALIASES:
            return COLOR_ALIASES[candidate]
    return None


# Unlike normalize_color, unknown names pass through (whitespace-collapsed and lowercased) so that
# API clients sending colours outside the vocabulary keep working.
def canonical_color(name: str) -> str:
    key = _color_key(name)
    return normalize_color(key) or key


# The family of a shade, an alias of one, or a family name itself, so that a preference stated on
# one shade (navy) also matches its neighbours (sapphire). None for names outside the vocabulary.
def color_family(name: str) -> str | None:
    key = _color_key(name)
    for candidate in (key, key.replace(" ", "-")):
        if candidate in COLOR_FAMILIES:
            return candidate
    color = normalize_color(key)
    return COLOR_FAMILY[color] if color else None


def canonical_primary_color(name: str) -> str | None:
    return canonical_color(name) or None


def canonical_colors(names: list[str]) -> list[str]:
    return list(dict.fromkeys(c for c in map(canonical_color, names) if c))


def types_for_role(role: str) -> list[str]:
    # Derived from the vocabulary rather than restated, so an outfit prompt cannot drift from the
    # taxonomy the tagger validates against. For example, base_top is everything a separates top
    # may be (shirt, sweater, tank-top, ...), not a hand-kept subset.
    return [entry["value"] for entry in _DATA["types"] if entry["role"] == role]


def render_tagging_prompt(template: str) -> str:
    return (
        template.replace("<<TYPES>>", ", ".join(TYPES))
        .replace(
            "<<SUBTYPES>>",
            "\n".join(f"- {type_} → {', '.join(subtypes)}" for type_, subtypes in SUBTYPES.items()),
        )
        .replace("<<MATERIALS>>", ", ".join(MATERIALS))
        .replace("<<FORMALITY>>", ", ".join(FORMALITY))
        .replace("<<COLORS>>", ", ".join(COLORS))
        .replace("<<PATTERNS>>", ", ".join(PATTERNS))
        .replace("<<STYLES>>", ", ".join(STYLES))
        .replace("<<SEASONS>>", ", ".join(SEASONS))
        .replace("<<FITS>>", ", ".join(FITS))
    )


def render_outfit_prompt(template: str) -> str:
    # Outfit prompts name the garments that fill each role; <<ROLE_TYPES>> tokens are filled from
    # ITEM_ROLE so separates, one-piece and legwear lists stay in step with the vocabulary.
    for role in ROLES:
        template = template.replace(f"<<{role.upper()}_TYPES>>", ", ".join(types_for_role(role)))
    layerable = ", ".join(t for t in TYPES if t in LAYERABLE_TOP_TYPES)
    return template.replace("<<LAYERABLE_TOP_TYPES>>", layerable)
