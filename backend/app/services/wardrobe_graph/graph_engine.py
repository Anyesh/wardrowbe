"""Grafo de compatibilidade, geração de looks e Gap Analyzer.

Tudo é determinístico: mesma entrada, mesmo top-N e mesma nota. Nenhum passo usa sorteio, e
todo desempate cai no id da peça.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from app.services.wardrobe_graph.color_math import delta_e_2000
from app.services.wardrobe_graph.compatibility import compute_edge
from app.services.wardrobe_graph.domain import Edge, GraphPiece, Reason, piece_from_names
from app.utils.garment_vocabulary import ROLES

# Nota média mínima para um look contar como válido na análise de lacunas.
VALID_OUTFIT_SCORE = 0.6
# Quantas peças de cada papel entram na busca, escolhidas pela centralidade. Limita a
# explosão combinatória: com 500 peças há mais de um milhão de combinações de três peças.
CANDIDATES_PER_SLOT = 25
# Peça com este número de looks válidos, ou menos, é considerada órfã.
ORPHAN_MAX_OUTFITS = 2
# Uma sugestão que repete uma peça já existente (mesmo tipo, cor muito parecida) não destrava nada.
DUPLICATE_MAX_DELTA_E = 12.0

SILHOUETTES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("separates", ("base_top", "bottom", "footwear")),
    ("one_piece", ("full_body", "footwear")),
    ("suit", ("base_top", "suit", "footwear")),
)
_ROLE_INDEX = {role: i for i, role in enumerate(ROLES)}


class WardrobeGraph:
    """Grafo não direcionado de peças, com recálculo incremental por peça."""

    def __init__(self) -> None:
        self._pieces: dict[str, GraphPiece] = {}
        self._edges: dict[tuple[str, str], Edge] = {}
        self._adjacent: dict[str, set[str]] = defaultdict(set)
        # Grau por peça, calculado sob demanda; qualquer alteração do grafo esvazia o cache.
        self._degree_cache: dict[str, float] = {}

    def __len__(self) -> int:
        return len(self._pieces)

    def __contains__(self, item_id: str) -> bool:
        return item_id in self._pieces

    @property
    def pieces(self) -> list[GraphPiece]:
        return [self._pieces[k] for k in sorted(self._pieces)]

    @property
    def edges(self) -> list[Edge]:
        return [self._edges[k] for k in sorted(self._edges)]

    def piece(self, item_id: str) -> GraphPiece | None:
        return self._pieces.get(item_id)

    def edge(self, a_id: str, b_id: str) -> Edge | None:
        return self._edges.get(tuple(sorted((a_id, b_id))))  # type: ignore[arg-type]

    def neighbors(self, item_id: str) -> list[str]:
        return sorted(self._adjacent.get(item_id, ()))

    def degree(self, item_id: str) -> float:
        """Soma dos pesos das arestas da peça."""
        cached = self._degree_cache.get(item_id)
        if cached is None:
            cached = round(
                sum(
                    self.edge(item_id, other).weight  # type: ignore[union-attr]
                    for other in self._adjacent.get(item_id, ())
                ),
                4,
            )
            self._degree_cache[item_id] = cached
        return cached

    def upsert(self, piece: GraphPiece) -> int:
        """Insere ou atualiza uma peça e refaz só as arestas dela. Devolve quantas ficaram."""
        self._degree_cache.clear()
        self._drop_edges(piece.id)
        self._pieces[piece.id] = piece
        for other_id in sorted(self._pieces):
            if other_id == piece.id:
                continue
            edge = compute_edge(piece, self._pieces[other_id])
            if edge is not None:
                self._edges[(edge.a_id, edge.b_id)] = edge
                self._adjacent[edge.a_id].add(edge.b_id)
                self._adjacent[edge.b_id].add(edge.a_id)
        return len(self._adjacent.get(piece.id, ()))

    def remove(self, item_id: str) -> bool:
        if item_id not in self._pieces:
            return False
        self._degree_cache.clear()
        self._drop_edges(item_id)
        del self._pieces[item_id]
        self._adjacent.pop(item_id, None)
        return True

    def _drop_edges(self, item_id: str) -> None:
        for other_id in list(self._adjacent.get(item_id, ())):
            self._edges.pop(tuple(sorted((item_id, other_id))), None)  # type: ignore[arg-type]
            self._adjacent[other_id].discard(item_id)
        self._adjacent[item_id] = set()

    @classmethod
    def from_stored(cls, pieces: Sequence[GraphPiece], edges: Sequence[Edge]) -> WardrobeGraph:
        """Monta o grafo a partir de arestas já calculadas, sem recalcular. Ignora arestas
        cujas pontas não estão em `pieces`."""
        graph = cls()
        graph._pieces = {p.id: p for p in pieces}
        for edge in edges:
            if edge.a_id in graph._pieces and edge.b_id in graph._pieces:
                graph._edges[(edge.a_id, edge.b_id)] = edge
                graph._adjacent[edge.a_id].add(edge.b_id)
                graph._adjacent[edge.b_id].add(edge.a_id)
        return graph

    def subgraph(self, keep_ids: set[str]) -> WardrobeGraph:
        """Cópia só com as peças de `keep_ids` e as arestas entre elas."""
        return WardrobeGraph.from_stored(
            [p for p in self.pieces if p.id in keep_ids],
            [e for e in self.edges if e.a_id in keep_ids and e.b_id in keep_ids],
        )

    @classmethod
    def from_pieces(cls, pieces: Sequence[GraphPiece]) -> WardrobeGraph:
        graph = cls()
        for piece in sorted(pieces, key=lambda p: p.id):
            graph.upsert(piece)
        return graph


@dataclass(frozen=True)
class OutfitCandidate:
    silhouette: str
    item_ids: tuple[str, ...]  # na ordem do corpo: de cima para baixo
    score: float  # média dos pesos de todos os pares
    reasons: tuple[Reason, ...]  # média da nota por código, sobre todos os pares
    weakest: tuple[str, str, float]  # o par de menor peso, o elo fraco do look


def _slot_candidates(graph: WardrobeGraph, role: str, anchors: set[str], limit: int) -> list[str]:
    in_role = [p.id for p in graph.pieces if p.role == role]
    anchored = [i for i in in_role if i in anchors]
    if anchored:
        return anchored
    in_role.sort(key=lambda i: (-graph.degree(i), i))
    return in_role[:limit]


def _build(
    graph: WardrobeGraph, slots: list[list[str]], index: int, chosen: list[str]
) -> Iterator[list[str]]:
    if index == len(slots):
        yield list(chosen)
        return
    for candidate in slots[index]:
        if all(graph.edge(candidate, other) is not None for other in chosen):
            chosen.append(candidate)
            yield from _build(graph, slots, index + 1, chosen)
            chosen.pop()


def _describe(graph: WardrobeGraph, silhouette: str, ids: list[str]) -> OutfitCandidate:
    ordered = sorted(
        ids,
        key=lambda i: (_ROLE_INDEX.get(graph.piece(i).role or "", len(ROLES)), i),  # type: ignore[union-attr]
    )
    edges = [
        graph.edge(ordered[i], ordered[j])
        for i in range(len(ordered))
        for j in range(i + 1, len(ordered))
    ]
    pairs = [e for e in edges if e is not None]
    scores: dict[str, list[float]] = defaultdict(list)
    for e in pairs:
        for r in e.reasons:
            scores[r.code].append(r.score)
    weakest = min(pairs, key=lambda e: (e.weight, e.a_id, e.b_id))
    return OutfitCandidate(
        silhouette=silhouette,
        item_ids=tuple(ordered),
        score=round(sum(e.weight for e in pairs) / len(pairs), 4),
        reasons=tuple(Reason(c, round(sum(v) / len(v), 4)) for c, v in sorted(scores.items())),
        weakest=(weakest.a_id, weakest.b_id, weakest.weight),
    )


def _iter_outfits(
    graph: WardrobeGraph, anchors: set[str], min_score: float, per_slot: int
) -> Iterator[OutfitCandidate]:
    anchor_pieces = [graph.piece(a) for a in sorted(anchors)]
    if any(p is None for p in anchor_pieces):
        return
    for name, roles in SILHOUETTES:
        # Âncoras fora dos papéis da silhueta (um casaco, por exemplo) entram como peças extras
        # e precisam combinar com todas as outras.
        extras = sorted(a.id for a in anchor_pieces if a and a.role not in roles)  # type: ignore[union-attr]
        slots = [_slot_candidates(graph, role, anchors, per_slot) for role in roles]
        if any(not s for s in slots):
            continue
        slots.extend([[e] for e in extras])
        for ids in _build(graph, slots, 0, []):
            if anchors <= set(ids):
                outfit = _describe(graph, name, ids)
                if outfit.score >= min_score:
                    yield outfit


def generate_outfits(
    graph: WardrobeGraph,
    *,
    top_n: int = 5,
    anchor_ids: Sequence[str] = (),
    min_score: float = 0.0,
    candidates_per_slot: int = CANDIDATES_PER_SLOT,
) -> list[OutfitCandidate]:
    """Os `top_n` melhores looks, com nota e justificativa. `anchor_ids` são peças obrigatórias."""
    outfits = _iter_outfits(graph, set(anchor_ids), min_score, candidates_per_slot)
    return sorted(outfits, key=lambda o: (-o.score, o.item_ids))[:top_n]


def count_outfits(
    graph: WardrobeGraph,
    *,
    anchor_ids: Sequence[str] = (),
    min_score: float = VALID_OUTFIT_SCORE,
    candidates_per_slot: int = CANDIDATES_PER_SLOT,
    limit: int | None = None,
) -> int:
    """Quantos looks válidos existem. Com `limit`, para de contar ao chegar nele (o resultado
    vira um mínimo): a enumeração completa cresce com o produto dos candidatos de cada vaga."""
    total = 0
    for _ in _iter_outfits(graph, set(anchor_ids), min_score, candidates_per_slot):
        total += 1
        if limit is not None and total >= limit:
            break
    return total


def degree_centrality(graph: WardrobeGraph) -> dict[str, float]:
    """Soma dos pesos das arestas de cada peça, dividida pelo máximo possível (n - 1)."""
    n = len(graph)
    if n < 2:
        return {p.id: 0.0 for p in graph.pieces}
    return {p.id: round(graph.degree(p.id) / (n - 1), 4) for p in graph.pieces}


@dataclass(frozen=True)
class OrphanPiece:
    item_id: str
    outfits: int
    centrality: float


@dataclass(frozen=True)
class GapSuggestion:
    name: str
    piece: GraphPiece
    new_outfits: int  # looks válidos que passam a existir com esta peça


@dataclass(frozen=True)
class GapReport:
    total_outfits: int
    orphans: tuple[OrphanPiece, ...]
    suggestions: tuple[GapSuggestion, ...]


def _archetype(
    name: str, item_type: str, colors: Sequence[str], formality: str, seasons: Sequence[str]
) -> tuple[str, GraphPiece]:
    return name, piece_from_names(
        f"gap:{name}", item_type, colors, formality=formality, seasons=seasons, pattern="solid"
    )


# Peças básicas que o Gap Analyzer testa por padrão. Todas usam tipos e cores do vocabulário.
DEFAULT_ARCHETYPES: tuple[tuple[str, GraphPiece], ...] = (
    _archetype("white-t-shirt", "t-shirt", ["white"], "casual", ["all-season"]),
    _archetype("light-blue-shirt", "shirt", ["light-blue"], "smart-casual", ["all-season"]),
    _archetype("gray-sweater", "sweater", ["gray"], "smart-casual", ["fall", "winter"]),
    _archetype("navy-pants", "pants", ["navy"], "smart-casual", ["all-season"]),
    _archetype("beige-pants", "pants", ["beige"], "smart-casual", ["spring", "summer", "fall"]),
    _archetype("dark-jeans", "jeans", ["navy"], "casual", ["all-season"]),
    _archetype("white-sneakers", "sneakers", ["white"], "casual", ["all-season"]),
    _archetype("brown-shoes", "shoes", ["brown"], "business-casual", ["all-season"]),
    _archetype("navy-blazer", "blazer", ["navy"], "business-casual", ["all-season"]),
    _archetype("beige-coat", "coat", ["beige"], "smart-casual", ["fall", "winter"]),
)


def _duplicates_existing(graph: WardrobeGraph, candidate: GraphPiece) -> bool:
    if not candidate.colors:
        return False
    for piece in graph.pieces:
        if piece.type == candidate.type and piece.colors:
            if delta_e_2000(piece.colors[0], candidate.colors[0]) <= DUPLICATE_MAX_DELTA_E:
                return True
    return False


# Teto das contagens do relatório de lacunas (acima disso o número é "pelo menos").
COUNT_CAP = 5000


def analyze_gaps(
    graph: WardrobeGraph,
    archetypes: Sequence[tuple[str, GraphPiece]] = DEFAULT_ARCHETYPES,
    *,
    top_n: int = 5,
    min_score: float = VALID_OUTFIT_SCORE,
) -> GapReport:
    """Peças órfãs e as peças básicas que mais destravariam looks com o acervo atual.

    O grafo é alterado durante a simulação e volta ao estado original ao final.
    """
    centrality = degree_centrality(graph)
    orphans = []
    for piece in graph.pieces:
        if piece.role in (None, "accessory"):
            continue
        outfits = count_outfits(
            graph, anchor_ids=(piece.id,), min_score=min_score, limit=ORPHAN_MAX_OUTFITS + 1
        )
        if outfits <= ORPHAN_MAX_OUTFITS:
            orphans.append(OrphanPiece(piece.id, outfits, centrality[piece.id]))
    orphans.sort(key=lambda o: (o.outfits, o.item_id))

    suggestions = []
    for name, candidate in archetypes:
        if candidate.id in graph or _duplicates_existing(graph, candidate):
            continue
        graph.upsert(candidate)
        try:
            gained = count_outfits(
                graph, anchor_ids=(candidate.id,), min_score=min_score, limit=COUNT_CAP
            )
        finally:
            graph.remove(candidate.id)
        if gained > 0:
            suggestions.append(GapSuggestion(name, candidate, gained))
    suggestions.sort(key=lambda s: (-s.new_outfits, s.name))

    return GapReport(
        total_outfits=count_outfits(graph, min_score=min_score, limit=COUNT_CAP),
        orphans=tuple(orphans),
        suggestions=tuple(suggestions[:top_n]),
    )
