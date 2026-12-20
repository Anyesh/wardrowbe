"""Regras determinísticas de aresta entre duas peças.

A nota final é uma média ponderada de cor, formalidade, estação e estampa. Conflitos duros
(papéis que não se vestem juntos, formalidade muito distante, estações opostas) eliminam a
aresta. Clima e ocasião ficam de fora: dependem do dia e entram na consulta, não no grafo.
"""

from __future__ import annotations

from app.services.wardrobe_graph.color_math import palette_harmony
from app.services.wardrobe_graph.domain import Edge, GraphPiece, Reason
from app.utils.garment_vocabulary import FORMALITY, LAYERABLE_TOP_TYPES

# Versão das regras e dos pesos. Subir quando qualquer número abaixo mudar, para que as
# arestas gravadas sejam recalculadas.
ENGINE_VERSION = "1"

WEIGHTS = {"color": 0.4, "formality": 0.3, "season": 0.2, "pattern": 0.1}

# Distância mínima na escala de formalidade que impede as peças de saírem juntas.
FORMALITY_HARD_GAP = 3
FORMALITY_SCORES = {
    0: ("FORMALITY_MATCH", 1.0),
    1: ("FORMALITY_CLOSE", 0.7),
    2: ("FORMALITY_FAR", 0.35),
}
UNKNOWN_FORMALITY = ("FORMALITY_UNKNOWN", 0.6)

SEASON_CYCLE = ("spring", "summer", "fall", "winter")
ALL_SEASON = "all-season"
UNKNOWN_SEASON = ("SEASON_UNKNOWN", 0.7)
PATTERN_CLASH_SCORE = 0.4


def roles_compatible(a: GraphPiece, b: GraphPiece) -> bool:
    """Se as duas peças podem estar no mesmo look pelo papel no corpo."""
    ra, rb = a.role, b.role
    if ra is None or rb is None:
        return False
    if "full_body" in (ra, rb):
        # Um vestido não convive com blusa, calça, terno nem com outro vestido.
        other = rb if ra == "full_body" else ra
        if other in {"base_top", "bottom", "suit", "full_body"}:
            return False
    if {ra, rb} == {"suit", "bottom"}:
        return False
    if ra == rb:
        if ra == "accessory":
            return a.type != b.type
        if ra == "base_top":
            # Um suéter vai por cima de uma camisa, mas dois suéteres ou duas camisas não.
            return (a.type in LAYERABLE_TOP_TYPES) != (b.type in LAYERABLE_TOP_TYPES)
        return False
    return True


def _formality(a: GraphPiece, b: GraphPiece) -> tuple[str, float] | None:
    if a.formality not in FORMALITY or b.formality not in FORMALITY:
        return UNKNOWN_FORMALITY
    gap = abs(FORMALITY.index(a.formality) - FORMALITY.index(b.formality))
    if gap >= FORMALITY_HARD_GAP:
        return None
    return FORMALITY_SCORES[gap]


def _season(a: GraphPiece, b: GraphPiece) -> tuple[str, float] | None:
    sa = {s.lower() for s in a.seasons if s.lower() in SEASON_CYCLE or s.lower() == ALL_SEASON}
    sb = {s.lower() for s in b.seasons if s.lower() in SEASON_CYCLE or s.lower() == ALL_SEASON}
    if not sa or not sb:
        return UNKNOWN_SEASON
    if ALL_SEASON in sa or ALL_SEASON in sb or sa & sb:
        return ("SEASON_MATCH", 1.0)
    gap = min(
        min(
            (SEASON_CYCLE.index(x) - SEASON_CYCLE.index(y)) % 4,
            (SEASON_CYCLE.index(y) - SEASON_CYCLE.index(x)) % 4,
        )
        for x in sa
        for y in sb
    )
    return ("SEASON_ADJACENT", 0.6) if gap == 1 else None


def _is_patterned(piece: GraphPiece) -> bool:
    return bool(piece.pattern) and piece.pattern != "solid"


def compute_edge(a: GraphPiece, b: GraphPiece) -> Edge | None:
    """Aresta entre duas peças, ou None se não podem sair juntas. Simétrica em a e b."""
    if a.id == b.id or not roles_compatible(a, b):
        return None
    formality = _formality(a, b)
    season = _season(a, b)
    if formality is None or season is None:
        return None

    harmony = palette_harmony(a.colors, b.colors)
    reasons = [
        Reason(f"COLOR_{harmony.kind.upper()}", harmony.score),
        Reason(formality[0], formality[1]),
        Reason(season[0], season[1]),
    ]
    pattern_score = 1.0
    if _is_patterned(a) and _is_patterned(b):
        pattern_score = PATTERN_CLASH_SCORE
        reasons.append(Reason("PATTERN_CLASH", pattern_score))

    weight = (
        WEIGHTS["color"] * harmony.score
        + WEIGHTS["formality"] * formality[1]
        + WEIGHTS["season"] * season[1]
        + WEIGHTS["pattern"] * pattern_score
    )
    first, second = sorted((a.id, b.id))
    return Edge(first, second, round(weight, 4), tuple(sorted(reasons, key=lambda r: r.code)))
