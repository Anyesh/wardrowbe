"""Endpoints do motor de grafo: looks candidatos, relatório de lacunas e recálculo."""

import asyncio
from typing import Annotated
from uuid import UUID

from arq import create_pool
from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select

from app.config import get_settings
from app.database import DbSession
from app.models.item import ClothingItem
from app.models.user import User
from app.schemas.graph import (
    GraphGapResponse,
    GraphItemSummary,
    GraphOrphanResponse,
    GraphOutfitListResponse,
    GraphOutfitResponse,
    GraphReasonResponse,
    GraphResyncResponse,
    GraphStatusResponse,
    GraphSuggestionResponse,
)
from app.services.graph_service import GraphService
from app.services.wardrobe_graph import ENGINE_VERSION, analyze_gaps, generate_outfits
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException
from app.utils.rate_limit import rate_limit_by_user
from app.workers.graph_sync import enqueue_graph_sync
from app.workers.settings import get_redis_settings

router = APIRouter(prefix="/graph", tags=["graph"])

CurrentUser = Annotated[User, Depends(get_current_user)]


def _require_enabled() -> None:
    if not get_settings().graph_engine_enabled:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "GRAPH_ENGINE_DISABLED",
            "The wardrobe graph engine is disabled (GRAPH_ENGINE_ENABLED=false).",
        )


def _excluded_ids(user: User) -> set[UUID]:
    preferences = user.preferences
    return set(preferences.excluded_item_ids or []) if preferences else set()


async def _summaries(db: DbSession, ids: set[str]) -> dict[str, GraphItemSummary]:
    if not ids:
        return {}
    rows = await db.execute(select(ClothingItem).where(ClothingItem.id.in_([UUID(i) for i in ids])))
    return {str(i.id): GraphItemSummary.model_validate(i) for i in rows.scalars()}


@router.get("/status", response_model=GraphStatusResponse)
async def graph_status(db: DbSession, current_user: CurrentUser) -> GraphStatusResponse:
    stats = await GraphService(db).stats(current_user.id)
    return GraphStatusResponse(
        enabled=get_settings().graph_engine_enabled, engine_version=ENGINE_VERSION, **stats
    )


@router.get("/outfits", response_model=GraphOutfitListResponse)
async def graph_outfits(
    db: DbSession,
    current_user: CurrentUser,
    top_n: Annotated[int, Query(ge=1, le=20)] = 5,
    anchor_id: Annotated[list[UUID] | None, Query(description="Peças obrigatórias")] = None,
    min_score: Annotated[float, Query(ge=0, le=1)] = 0.0,
) -> GraphOutfitListResponse:
    """Os melhores looks do grafo, com nota e justificativa. Determinístico e sem IA."""
    _require_enabled()
    graph = await GraphService(db).usable_graph(current_user.id, _excluded_ids(current_user))
    anchors = [str(a) for a in anchor_id or []]
    candidates = await asyncio.to_thread(
        generate_outfits, graph, top_n=top_n, anchor_ids=anchors, min_score=min_score
    )
    summaries = await _summaries(db, {i for c in candidates for i in c.item_ids})
    return GraphOutfitListResponse(
        pieces_in_graph=len(graph),
        outfits=[
            GraphOutfitResponse(
                silhouette=c.silhouette,
                score=c.score,
                reasons=[GraphReasonResponse(code=r.code, score=r.score) for r in c.reasons],
                weakest_pair=[UUID(c.weakest[0]), UUID(c.weakest[1])],
                weakest_weight=c.weakest[2],
                items=[summaries[i] for i in c.item_ids if i in summaries],
            )
            for c in candidates
        ],
    )


@router.get("/gaps", response_model=GraphGapResponse)
async def graph_gaps(
    db: DbSession,
    current_user: CurrentUser,
    top_n: Annotated[int, Query(ge=1, le=10)] = 5,
) -> GraphGapResponse:
    """Peças órfãs e as peças básicas que mais destravariam looks com o acervo atual."""
    _require_enabled()
    await rate_limit_by_user(str(current_user.id), "graph_gaps", max_requests=10, window_seconds=60)
    graph = await GraphService(db).usable_graph(current_user.id, _excluded_ids(current_user))
    report = await asyncio.to_thread(analyze_gaps, graph, top_n=top_n)
    summaries = await _summaries(db, {o.item_id for o in report.orphans})
    return GraphGapResponse(
        total_outfits=report.total_outfits,
        orphans=[
            GraphOrphanResponse(
                item=summaries[o.item_id], outfits=o.outfits, centrality=o.centrality
            )
            for o in report.orphans
            if o.item_id in summaries
        ],
        suggestions=[
            GraphSuggestionResponse(
                name=s.name,
                type=s.piece.type,
                colors=["#{:02X}{:02X}{:02X}".format(*c.rgb) for c in s.piece.colors],
                formality=s.piece.formality,
                seasons=list(s.piece.seasons),
                new_outfits=s.new_outfits,
            )
            for s in report.suggestions
        ],
    )


@router.post("/resync", response_model=GraphResyncResponse)
async def graph_resync(db: DbSession, current_user: CurrentUser) -> GraphResyncResponse:
    """Enfileira o recálculo de todas as peças do usuário (na fila de imagens)."""
    _require_enabled()
    await rate_limit_by_user(
        str(current_user.id), "graph_resync", max_requests=2, window_seconds=60
    )
    ids = await GraphService(db).eligible_item_ids(current_user.id)
    try:
        redis = await create_pool(get_redis_settings())
    except Exception:
        raise CodedHTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "JOB_QUEUE_UNAVAILABLE",
            "Failed to connect to job queue",
        ) from None
    queued = 0
    try:
        for item_id in ids:
            queued += await enqueue_graph_sync(item_id, redis=redis)
    finally:
        await redis.aclose()
    return GraphResyncResponse(queued=queued, failed=len(ids) - queued)
