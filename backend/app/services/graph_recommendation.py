"""Candidatos de look do grafo para o fluxo de recomendação, com ou sem LLM.

Aplica ao grafo o contexto do dia (ocasião, estação, clima, preferências, peças a lavar) e
devolve os melhores looks que o motor determinístico encontra. Nenhuma chamada a LLM.
"""

from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem
from app.models.preference import UserPreference
from app.models.user import User
from app.services.graph_service import GraphService
from app.services.item_scorer import _formality_score, _season_score, _weather_score
from app.services.wardrobe_graph import OutfitCandidate, generate_outfits
from app.services.wardrobe_graph.graph_engine import VALID_OUTFIT_SCORE
from app.services.weather_service import WeatherData

# Notas mínimas das funções de ajuste do item_scorer para a peça entrar no look do dia.
MIN_FORMALITY_FIT = 0.5
MIN_SEASON_FIT = 0.6
MIN_WEATHER_FIT = 0.3

# Frase curta (em inglês, como o restante do texto gerado no servidor) para cada código de aresta.
REASON_TEXT = {
    "COLOR_NEUTRAL": "A neutral base lets the colours work together.",
    "COLOR_MONOCHROMATIC": "Tones of the same colour family keep the look cohesive.",
    "COLOR_ANALOGOUS": "Neighbouring colours blend naturally.",
    "COLOR_COMPLEMENTARY": "Opposite colours make the look stand out.",
    "FORMALITY_MATCH": "Every piece sits at the same level of formality.",
    "SEASON_MATCH": "All pieces suit the season.",
}


async def graph_candidates(
    db: AsyncSession,
    user: User,
    *,
    occasion: str,
    season: str,
    weather: WeatherData | None,
    preferences: UserPreference | None,
    exclude_ids: Iterable[UUID] = (),
    include_ids: Iterable[UUID] = (),
    avoid_combinations: Iterable[frozenset[UUID]] = (),
    top_n: int = 5,
) -> tuple[list[OutfitCandidate], dict[UUID, ClothingItem]]:
    """Melhores looks do grafo para hoje e as peças deles. Lista vazia se nada serve."""
    include = set(include_ids)
    graph = await GraphService(db).usable_graph(user.id)
    if not len(graph):
        return [], {}

    rows = await db.execute(
        select(ClothingItem).where(ClothingItem.id.in_([UUID(p.id) for p in graph.pieces]))
    )
    items = {item.id: item for item in rows.scalars()}

    excluded = set(exclude_ids)
    if preferences and preferences.excluded_item_ids:
        excluded |= set(preferences.excluded_item_ids)

    keep: set[str] = set()
    for item_id, item in items.items():
        if item_id in excluded and item_id not in include:
            continue
        if item_id not in include:
            if _formality_score(item, occasion) < MIN_FORMALITY_FIT:
                continue
            if _season_score(item, season, weather, preferences) < MIN_SEASON_FIT:
                continue
            if weather is not None and _weather_score(item, weather, preferences) < MIN_WEATHER_FIT:
                continue
        keep.add(str(item_id))

    avoid = set(avoid_combinations)
    # Pede a mais para ainda sobrar `top_n` depois de tirar o que foi usado há pouco.
    ranked = generate_outfits(
        graph.subgraph(keep),
        top_n=top_n + len(avoid),
        anchor_ids=[str(i) for i in include],
        min_score=VALID_OUTFIT_SCORE,
    )
    fresh = [c for c in ranked if frozenset(UUID(i) for i in c.item_ids) not in avoid]
    return fresh[:top_n], items


def explain(candidate: OutfitCandidate) -> dict:
    """Texto curto e dados estruturados de um look do grafo, no formato que a recomendação grava."""
    highlights = [
        REASON_TEXT[r.code] for r in candidate.reasons if r.code in REASON_TEXT and r.score >= 0.8
    ]
    return {
        "headline": f"Matched look ({candidate.score:.0%} compatible)",
        "highlights": highlights[:3],
        "_engine": "wardrobe_graph",
        "graph": {
            "score": candidate.score,
            "silhouette": candidate.silhouette,
            "reasons": [{"code": r.code, "score": r.score} for r in candidate.reasons],
        },
    }
