"""Tipos do motor de grafo. Independentes de SQLAlchemy: o chamador converte suas peças."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.services.wardrobe_graph.color_math import Color
from app.utils.garment_vocabulary import ITEM_ROLE


@dataclass(frozen=True)
class GraphPiece:
    """Peça como o motor a enxerga. `id` é texto (str do UUID) para ordenar de forma estável."""

    id: str
    type: str
    formality: str | None = None
    seasons: tuple[str, ...] = ()
    pattern: str | None = None
    colors: tuple[Color, ...] = ()

    @property
    def role(self) -> str | None:
        return ITEM_ROLE.get((self.type or "").lower())


def piece_from_names(
    piece_id: str,
    item_type: str,
    colors: Sequence[str] = (),
    *,
    formality: str | None = None,
    seasons: Sequence[str] = (),
    pattern: str | None = None,
) -> GraphPiece:
    """Monta uma peça a partir de nomes do vocabulário (a primeira cor é a dominante)."""
    found = [c for c in (Color.from_name(n) for n in colors) if c is not None]
    n = len(found)
    # Fatias decrescentes (a cor principal pesa mais), somando 1.
    weights = [n - i for i in range(n)]
    total = sum(weights) or 1
    shaped = tuple(c.with_share(w / total) for c, w in zip(found, weights, strict=True))
    return GraphPiece(
        id=piece_id,
        type=item_type,
        formality=formality,
        seasons=tuple(seasons),
        pattern=pattern,
        colors=shaped,
    )


@dataclass(frozen=True)
class Reason:
    """Justificativa determinística de uma aresta: um código estável e a nota que ele recebeu."""

    code: str
    score: float


@dataclass(frozen=True)
class Edge:
    a_id: str  # sempre o menor id, na ordem de texto
    b_id: str
    weight: float  # 0 a 1
    reasons: tuple[Reason, ...]
