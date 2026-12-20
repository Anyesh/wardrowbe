"""Jobs do motor de grafo: recálculo por peça (fila de imagens) e varredura de pendências."""

import logging
from uuid import UUID

from arq import create_pool

from app.config import get_settings
from app.services.graph_service import GraphService
from app.workers.db import get_db_session
from app.workers.queues import IMAGE_QUEUE
from app.workers.settings import get_redis_settings

logger = logging.getLogger(__name__)

# Quantas peças pendentes a varredura enfileira por execução.
RESYNC_BATCH = 200


async def enqueue_graph_sync(
    item_id: UUID | str,
    *,
    redis=None,
    defer_seconds: float = 0,
    job_id: str | None = None,
) -> bool:
    """Pede o recálculo do grafo de uma peça. Nunca levanta e não faz nada com o motor desligado.

    Quem chama de uma requisição deve passar `defer_seconds`: o job roda em outro processo e
    precisa esperar o commit da requisição. A varredura periódica cobre o que se perder.
    """
    if not get_settings().graph_engine_enabled:
        return False
    owned = None
    try:
        if redis is None:
            redis = owned = await create_pool(get_redis_settings())
        await redis.enqueue_job(
            "sync_item_graph",
            str(item_id),
            _queue_name=IMAGE_QUEUE,
            _defer_by=defer_seconds or None,
            _job_id=job_id,
        )
        return True
    except Exception as exc:
        logger.warning("Não foi possível enfileirar o grafo da peça %s: %s", item_id, exc)
        return False
    finally:
        if owned is not None:
            await owned.aclose()


async def sync_item_graph(ctx: dict, item_id: str) -> dict:
    """Recalcula o perfil de cor e as arestas de uma peça. Nenhuma chamada a LLM."""
    if not get_settings().graph_engine_enabled:
        return {"status": "skipped", "reason": "graph engine disabled"}
    db = get_db_session(ctx)
    try:
        outcome = await GraphService(db).sync_item(UUID(item_id))
        await db.commit()
        return {"status": outcome, "item_id": item_id}
    except Exception as exc:
        # Um erro aqui não deve fazer o arq repetir sem fim; a varredura tenta de novo depois.
        logger.exception("Falha ao sincronizar o grafo da peça %s", item_id)
        await db.rollback()
        return {"status": "error", "item_id": item_id, "error": str(exc)}
    finally:
        await db.close()


async def resync_stale_graph_profiles(ctx: dict) -> None:
    """Enfileira o recálculo das peças sem perfil, desatualizadas ou que saíram do grafo."""
    if not get_settings().graph_engine_enabled:
        return
    db = get_db_session(ctx)
    try:
        ids = await GraphService(db).stale_item_ids(RESYNC_BATCH)
    finally:
        await db.close()
    queued = 0
    for item_id in ids:
        # O mesmo id de job evita enfileirar a mesma peça de novo enquanto o resultado do
        # anterior ainda está guardado.
        if await enqueue_graph_sync(item_id, redis=ctx.get("redis"), job_id=f"graph:{item_id}"):
            queued += 1
    if ids:
        logger.info("Grafo: %d de %d peças pendentes enfileiradas", queued, len(ids))
