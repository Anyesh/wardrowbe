"""Checks that the pieces of an outfit go together, from what is known about each of them."""

from app.utils.clothing import LAYER_ROLES
from app.utils.garment_vocabulary import ITEM_ROLE

# Fabrics with so much texture that wearing two of them looks like a mistaken suit.
STATEMENT_FABRICS = {"corduroy": "corded", "velvet": "corded", "tweed": "tweed"}
WARM_UNDER_BLAZER = {"sweater", "sweatshirt", "hoodie", "cardigan"}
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
    clashes in one wardrobe can be the look someone wants. A piece whose fabric is unknown never
    counts against the outfit.
    """
    worn = [
        (ITEM_ROLE.get(type_), type_, tags.get("weight"), tags.get("material"))
        for type_, tags in pieces
    ]
    tops = {w for role, _, w, _ in worn if role in ("base_top", "mid_layer", "full_body") and w}
    lowers = {w for role, _, w, _ in worn if role in ("bottom", "suit") and w}
    problems = []

    # A thin tee under a jumper is ordinary, so the upper half is as heavy as its heaviest piece.
    upper = next((w for w in ("heavy", "medium", "light") if w in tops), None)
    if upper and lowers and {upper, *lowers} >= {"light", "heavy"}:
        problems.append("a summer-weight piece is worn with a winter-weight one")
    if "heavy" in tops | lowers and any(
        role in LAYER_ROLES and weight == "light" for role, _, weight, _ in worn
    ):
        problems.append("a summer-weight layer goes over winter-weight clothes")

    if any(type_ in WARM_UNDER_BLAZER for type_, _ in pieces) and any(
        type_ == "blazer" and tags.get("weight") == "light" for type_, tags in pieces
    ):
        problems.append("a summer blazer goes over a sweater or cardigan")

    textures = [
        STATEMENT_FABRICS[material]
        for role, _, _, material in worn
        if material in STATEMENT_FABRICS and role not in ("footwear", "accessory")
    ]
    if len(textures) != len(set(textures)):
        problems.append("the same textured fabric is worn twice")

    if (
        upper == "light"
        and lowers == {"light"}
        and any(type_ == "boots" for _, type_, _, _ in worn)
    ):
        problems.append("boots are worn with summer-weight clothes")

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
