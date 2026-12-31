"""Checks that the pieces of an outfit go together, from what is known about each of them."""

from app.utils.clothing import LAYER_ROLES
from app.utils.garment_vocabulary import ITEM_ROLE

PLAIN_PATTERNS = {None, "solid"}
LOOSE_FITS = {"relaxed", "oversized"}
TROUSERS = {"pants", "jeans"}
SHORT_BOOTS = ("ankle", "chelsea")


def _may_be_short_boots(type_: str, tags: dict) -> bool:
    subtype = (tags.get("subtype") or "").lower()
    return type_ == "boots" and (not subtype or any(name in subtype for name in SHORT_BOOTS))


def outfit_conflicts(pieces: list[tuple[str, dict]]) -> list[str]:
    """Why these pieces clash, given each one's type and tags. Empty when nothing is known to.

    Nothing here forbids an outfit: it only decides which options are shown first, because what
    clashes in one wardrobe can be the look someone wants.
    """
    problems = []
    patterned = [
        (tags.get("pattern"), tags.get("primary_color"), tags.get("material"))
        for type_, tags in pieces
        if tags.get("pattern") not in PLAIN_PATTERNS
        and ITEM_ROLE.get(type_) in LAYER_ROLES | {"base_top", "full_body", "bottom", "suit"}
    ]
    # A waistcoat and trousers in one pinstripe are a set. An unknown colour proves no such thing.
    is_set = len(set(patterned)) == 1 and patterned[0][1] is not None
    if len(patterned) > 1 and not is_set:
        problems.append("two patterned pieces are worn together")
    return problems


def outfit_doubts(pieces: list[tuple[str, dict]]) -> list[str]:
    """Combinations that often disappoint, a milder reason than a clash to show others first."""
    doubts = []
    loose_trousers = any(
        type_ in TROUSERS and tags.get("fit") in LOOSE_FITS for type_, tags in pieces
    )
    if loose_trousers and any(_may_be_short_boots(type_, tags) for type_, tags in pieces):
        doubts.append("ankle boots under loose trousers")
    return doubts
