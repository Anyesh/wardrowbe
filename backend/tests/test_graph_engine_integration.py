"""Motor de grafo integrado ao Wardrowbe: sincronização, endpoints, fila e recomendação sem IA."""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm.attributes import set_committed_value

from app.config import get_settings
from app.models.graph import ItemGraphEdge, ItemGraphProfile
from app.models.item import ClothingItem, ItemStatus
from app.services.ai_service import AIDisabledError
from app.services.graph_service import GraphService, input_hash
from app.services.recommendation_service import AIRecommendationError, RecommendationService
from app.workers.graph_sync import (
    enqueue_graph_sync,
    resync_stale_graph_profiles,
    sync_item_graph,
)


@pytest.fixture
def graph_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "graph_engine_enabled", True)
    monkeypatch.setattr(get_settings(), "graph_cutout_provider", "off")


def _item(user_id, item_type, color, **kwargs) -> ClothingItem:
    defaults = {
        "formality": "casual",
        "season": ["spring", "summer", "fall", "winter"],
        "primary_color": color,
        "colors": [color],
        "image_path": f"inexistente/{item_type}-{color}.jpg",
        "status": ItemStatus.ready,
    }
    return ClothingItem(user_id=user_id, type=item_type, **{**defaults, **kwargs})


async def _wardrobe(db, user_id) -> list[ClothingItem]:
    items = [
        _item(user_id, "shirt", "white"),
        _item(user_id, "t-shirt", "navy"),
        _item(user_id, "jeans", "navy"),
        _item(user_id, "pants", "black"),
        _item(user_id, "sneakers", "white"),
        _item(user_id, "shoes", "black"),
    ]
    db.add_all(items)
    await db.commit()
    return items


async def _sync_all(db, items) -> None:
    service = GraphService(db)
    for item in items:
        await service.sync_item(item.id)
    await db.commit()


async def _count(db, model) -> int:
    return (await db.execute(select(func.count()).select_from(model))).scalar_one()


class TestSyncItem:
    @pytest.mark.asyncio
    async def test_creates_profile_and_edges(self, db_session, test_user, graph_on):
        items = await _wardrobe(db_session, test_user.id)
        assert await GraphService(db_session).sync_item(items[0].id) == "synced"
        await db_session.commit()
        profile = await db_session.get(ItemGraphProfile, items[0].id)
        assert profile.color_source in {"vocabulary", "center", "mask"}
        assert profile.lab_colors
        assert await GraphService(db_session).sync_item(items[2].id) == "synced"
        await db_session.commit()
        edges = (await db_session.execute(select(ItemGraphEdge))).scalars().all()
        assert edges
        assert all(e.item_a_id < e.item_b_id for e in edges)

    @pytest.mark.asyncio
    async def test_unchanged_skips_rewrite(self, db_session, test_user, graph_on):
        items = await _wardrobe(db_session, test_user.id)
        await _sync_all(db_session, items[:2])
        assert await GraphService(db_session).sync_item(items[0].id) == "unchanged"

    @pytest.mark.asyncio
    async def test_color_change_resyncs(self, db_session, test_user, graph_on):
        items = await _wardrobe(db_session, test_user.id)
        await _sync_all(db_session, items)
        before = input_hash(items[0])
        items[0].primary_color = "red"
        items[0].colors = ["red"]
        await db_session.commit()
        assert input_hash(items[0]) != before
        assert await GraphService(db_session).sync_item(items[0].id) == "synced"

    @pytest.mark.asyncio
    async def test_archived_and_missing(self, db_session, test_user, graph_on):
        items = await _wardrobe(db_session, test_user.id)
        await _sync_all(db_session, items)
        assert await _count(db_session, ItemGraphProfile) >= len(items)
        items[0].is_archived = True
        await db_session.commit()
        service = GraphService(db_session)
        assert await service.sync_item(items[0].id) == "removed"
        await db_session.commit()
        assert await db_session.get(ItemGraphProfile, items[0].id) is None
        edges = (
            (
                await db_session.execute(
                    select(ItemGraphEdge).where(
                        (ItemGraphEdge.item_a_id == items[0].id)
                        | (ItemGraphEdge.item_b_id == items[0].id)
                    )
                )
            )
            .scalars()
            .all()
        )
        assert edges == []
        assert await service.sync_item(uuid4()) == "missing"

    @pytest.mark.asyncio
    async def test_stale_ids_lists_unsynced(self, db_session, test_user, graph_on):
        items = await _wardrobe(db_session, test_user.id)
        await _sync_all(db_session, items[:3])
        stale = await GraphService(db_session).stale_item_ids(1000)
        assert {i.id for i in items[3:]} <= set(stale)
        assert not {i.id for i in items[:3]} & set(stale)


class TestUsableGraph:
    @pytest.mark.asyncio
    async def test_drops_needs_wash(self, db_session, test_user, graph_on):
        items = await _wardrobe(db_session, test_user.id)
        await _sync_all(db_session, items)
        items[0].needs_wash = True
        await db_session.commit()
        graph = await GraphService(db_session).usable_graph(test_user.id)
        assert str(items[0].id) not in {p.id for p in graph.pieces}


class TestEnqueue:
    @pytest.mark.asyncio
    async def test_flag_off_does_nothing(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "graph_engine_enabled", False)
        redis = AsyncMock()
        assert await enqueue_graph_sync("x", redis=redis) is False
        redis.enqueue_job.assert_not_called()

    @pytest.mark.asyncio
    async def test_enqueues_on_image_queue(self, graph_on):
        redis = AsyncMock()
        assert await enqueue_graph_sync("abc", redis=redis, defer_seconds=3) is True
        args, kwargs = redis.enqueue_job.call_args
        assert args == ("sync_item_graph", "abc")
        assert kwargs["_queue_name"] == "arq:images"

    @pytest.mark.asyncio
    async def test_failure_is_swallowed(self, graph_on):
        redis = AsyncMock()
        redis.enqueue_job.side_effect = RuntimeError("redis fora")
        assert await enqueue_graph_sync("abc", redis=redis) is False


class TestWorkerJobs:
    @pytest.mark.asyncio
    async def test_job_skips_when_disabled(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "graph_engine_enabled", False)
        assert (await sync_item_graph({}, "x"))["status"] == "skipped"

    @pytest.mark.asyncio
    async def test_job_syncs_item(self, db_session, test_user, graph_on):
        items = await _wardrobe(db_session, test_user.id)
        with patch("app.workers.graph_sync.get_db_session", return_value=db_session):
            result = await sync_item_graph({}, str(items[0].id))
        assert result["status"] == "synced"

    @pytest.mark.asyncio
    async def test_cron_enqueues_stale(self, db_session, test_user, graph_on, monkeypatch):
        # O banco de teste acumula peças de outros testes; o lote não pode deixar as nossas de fora.
        monkeypatch.setattr("app.workers.graph_sync.RESYNC_BATCH", 1_000_000)
        items = await _wardrobe(db_session, test_user.id)
        redis = AsyncMock()
        with patch("app.workers.graph_sync.get_db_session", return_value=db_session):
            await resync_stale_graph_profiles({"redis": redis})
        queued = {c.args[1] for c in redis.enqueue_job.call_args_list}
        assert {str(i.id) for i in items} <= queued


class TestEndpoints:
    @pytest.mark.asyncio
    async def test_requires_auth(self, client):
        assert (await client.get("/api/v1/graph/status")).status_code in (401, 403)

    @pytest.mark.asyncio
    async def test_disabled_returns_503(self, client, auth_headers, monkeypatch):
        monkeypatch.setattr(get_settings(), "graph_engine_enabled", False)
        response = await client.get("/api/v1/graph/outfits", headers=auth_headers)
        assert response.status_code == 503
        assert "GRAPH_ENGINE_DISABLED" in response.text

    @pytest.mark.asyncio
    async def test_outfits_with_scores_and_reasons(
        self, client, auth_headers, db_session, test_user, graph_on
    ):
        await _sync_all(db_session, await _wardrobe(db_session, test_user.id))
        response = await client.get("/api/v1/graph/outfits?top_n=3", headers=auth_headers)
        assert response.status_code == 200
        outfits = response.json()["outfits"]
        assert outfits
        assert 0 < outfits[0]["score"] <= 1
        assert outfits[0]["reasons"]
        again = await client.get("/api/v1/graph/outfits?top_n=3", headers=auth_headers)
        assert again.json() == response.json()  # reprodutível

    @pytest.mark.asyncio
    async def test_gaps_report(self, client, auth_headers, db_session, test_user, graph_on):
        await _sync_all(db_session, await _wardrobe(db_session, test_user.id))
        response = await client.get("/api/v1/graph/gaps", headers=auth_headers)
        assert response.status_code == 200
        assert "orphans" in response.json()


class TestRecommendationFallback:
    @pytest.fixture(autouse=True)
    def _preferences_loaded(self, test_user):
        # No caminho da requisição o usuário já vem com as preferências carregadas.
        set_committed_value(test_user, "preferences", None)

    @pytest.mark.asyncio
    async def test_ai_disabled_uses_graph_without_llm(
        self, db_session, test_user, graph_on, monkeypatch
    ):
        await _sync_all(db_session, await _wardrobe(db_session, test_user.id))
        service = RecommendationService(db_session)
        monkeypatch.setattr(
            "app.services.recommendation_service.require_internal_ai",
            lambda *_: (_ for _ in ()).throw(AIDisabledError("text")),
        )
        with patch("app.services.recommendation_service.AIService") as ai:
            outfits = await service.generate_recommendations(test_user, "casual")
        ai.assert_not_called()
        assert len(outfits) == 1
        assert len(outfits[0].items) >= 2

    @pytest.mark.asyncio
    async def test_ai_error_falls_back(self, db_session, test_user, graph_on):
        await _sync_all(db_session, await _wardrobe(db_session, test_user.id))
        service = RecommendationService(db_session)
        with patch.object(
            service, "_generate_with_ai", AsyncMock(side_effect=AIRecommendationError("fora"))
        ):
            outfits = await service.generate_recommendations(test_user, "casual")
        assert outfits

    @pytest.mark.asyncio
    async def test_flag_off_keeps_original_error(self, db_session, test_user, monkeypatch):
        monkeypatch.setattr(get_settings(), "graph_engine_enabled", False)
        service = RecommendationService(db_session)
        with (
            patch.object(
                service, "_generate_with_ai", AsyncMock(side_effect=AIRecommendationError("fora"))
            ),
            pytest.raises(AIRecommendationError),
        ):
            await service.generate_recommendations(test_user, "casual")

    @pytest.mark.asyncio
    async def test_empty_graph_reraises(self, db_session, test_user, graph_on):
        service = RecommendationService(db_session)
        with (
            patch.object(
                service, "_generate_with_ai", AsyncMock(side_effect=AIRecommendationError("fora"))
            ),
            pytest.raises(AIRecommendationError),
        ):
            await service.generate_recommendations(test_user, "casual")
