"""Cola entre o Wardrowbe e o motor de grafo: lê peças, grava perfis e arestas no PostgreSQL.

O motor em `app.services.wardrobe_graph` é puro; tudo que toca banco, disco ou rede fica aqui.
Nada neste arquivo chama um LLM.
"""

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from uuid import UUID

from PIL import Image
from sqlalchemy import and_, delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.graph import ItemGraphEdge, ItemGraphProfile
from app.models.item import ClothingItem, ItemStatus
from app.services import background_removal
from app.services.wardrobe_graph import (
    ENGINE_VERSION,
    GraphPiece,
    PaletteResult,
    WardrobeGraph,
    build_palette,
    compute_edge,
    cut_out,
)
from app.services.wardrobe_graph.color_math import Color, is_neutral
from app.services.wardrobe_graph.domain import Edge, Reason
from app.utils.garment_vocabulary import ITEM_ROLE

logger = logging.getLogger(__name__)

# Postgres aceita 32767 parâmetros por comando; uma aresta usa 5.
_EDGE_WRITE_BATCH = 1000


def is_graph_eligible(item: ClothingItem) -> bool:
    """Só peça pronta, não arquivada e de tipo conhecido entra no grafo."""
    return (
        item.status == ItemStatus.ready
        and not item.is_archived
        and (item.type or "").lower() in ITEM_ROLE
    )


def _named_colors(item: ClothingItem) -> list[str]:
    return [c for c in [item.primary_color, *(item.colors or [])] if c]


def _color_user_edited(item: ClothingItem) -> bool:
    keys = (item.tags or {}).get("user_edited_keys") or []
    return "colors" in keys or "primary_color" in keys


def _cutout_provider():
    """Provedor de máscara permitido pela configuração, ou None."""
    settings = get_settings()
    mode = settings.graph_cutout_provider
    if mode == "off" or (mode == "local" and settings.bg_removal_provider != "rembg"):
        return None
    try:
        return background_removal.get_provider()
    except Exception as exc:
        logger.warning("Provedor de remoção de fundo indisponível para o grafo: %s", exc)
        return None


def input_hash(item: ClothingItem) -> str:
    """Resume tudo que muda o perfil de cor ou as arestas da peça."""
    settings = get_settings()
    payload = {
        "engine": ENGINE_VERSION,
        "type": (item.type or "").lower(),
        "formality": item.formality,
        "season": sorted(item.season or []),
        "pattern": item.pattern,
        "colors": _named_colors(item),
        "edited": _color_user_edited(item),
        "image": item.image_path,
        "cutout": settings.graph_cutout_provider,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def analyze_photo(
    photo: Path | None, names: list[str], user_edited: bool
) -> tuple[PaletteResult, float | None]:
    """Paleta da foto (com máscara quando houver provedor). Bloqueante: rode em thread."""
    image = None
    if photo is not None and photo.exists():
        try:
            with Image.open(photo) as opened:
                image = opened.convert("RGB")
        except Exception as exc:
            logger.warning("Foto ilegível para o grafo (%s): %s", photo, exc)

    mask, coverage = None, None
    if image is not None and not user_edited:
        provider = _cutout_provider()
        if provider is not None:
            cutout = cut_out(image, provider)
            mask, coverage = cutout.mask, cutout.coverage
    return build_palette(image, mask, names, user_edited=user_edited), coverage


def piece_from_row(
    item_id: UUID,
    item_type: str | None,
    formality: str | None,
    seasons: list[str] | None,
    pattern: str | None,
    lab_colors: list[dict],
) -> GraphPiece:
    return GraphPiece(
        id=str(item_id),
        type=(item_type or "").lower(),
        formality=formality,
        seasons=tuple(seasons or ()),
        pattern=pattern,
        colors=tuple(Color.from_lab_dict(c) for c in lab_colors),
    )


class GraphService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def sync_item(self, item_id: UUID) -> str:
        """Refaz o perfil de cor e as arestas de uma peça. Devolve o que aconteceu:
        missing, removed, unchanged ou synced."""
        item = (
            await self.db.execute(select(ClothingItem).where(ClothingItem.id == item_id))
        ).scalar_one_or_none()
        if item is None:
            return "missing"
        if not is_graph_eligible(item):
            await self._drop(item_id)
            return "removed"

        digest = input_hash(item)
        profile = await self.db.get(ItemGraphProfile, item_id)
        if profile and profile.input_hash == digest and profile.engine_version == ENGINE_VERSION:
            if profile.source_updated_at != item.updated_at:
                profile.source_updated_at = item.updated_at
            return "unchanged"

        photo = Path(get_settings().storage_path) / item.image_path if item.image_path else None
        palette, coverage = await asyncio.to_thread(
            analyze_photo, photo, _named_colors(item), _color_user_edited(item)
        )

        # Uma sincronização por usuário de cada vez, para as arestas de duas peças novas não
        # se calcularem uma contra a versão antiga da outra.
        await self.db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"graph:{item.user_id}"},
        )
        values = {
            "item_id": item.id,
            "user_id": item.user_id,
            "lab_colors": [c.to_lab_dict() for c in palette.colors],
            "hsl_colors": [c.to_hsl_dict() for c in palette.colors],
            "neutral_flag": is_neutral(palette.colors[0]) if palette.colors else None,
            "color_source": palette.source,
            "mask_coverage": coverage,
            "input_hash": digest,
            "source_updated_at": item.updated_at,
            "engine_version": ENGINE_VERSION,
            "updated_at": func.now(),
        }
        stmt = insert(ItemGraphProfile).values(**values)
        await self.db.execute(
            stmt.on_conflict_do_update(
                index_elements=["item_id"],
                set_={k: stmt.excluded[k] for k in values if k not in ("item_id", "user_id")},
            )
        )
        piece = piece_from_row(
            item.id, item.type, item.formality, item.season, item.pattern, values["lab_colors"]
        )
        await self._rewrite_edges(item.user_id, piece)
        return "synced"

    async def _drop(self, item_id: UUID) -> None:
        await self._delete_edges(item_id)
        await self.db.execute(delete(ItemGraphProfile).where(ItemGraphProfile.item_id == item_id))

    async def _delete_edges(self, item_id: UUID) -> None:
        await self.db.execute(
            delete(ItemGraphEdge).where(
                or_(ItemGraphEdge.item_a_id == item_id, ItemGraphEdge.item_b_id == item_id)
            )
        )

    async def _rewrite_edges(self, user_id: UUID, piece: GraphPiece) -> None:
        others = [p for p in await self._load_pieces(user_id) if p.id != piece.id]
        edges = [e for e in (compute_edge(piece, o) for o in others) if e is not None]
        await self._delete_edges(UUID(piece.id))
        rows = [
            {
                "item_a_id": UUID(e.a_id),
                "item_b_id": UUID(e.b_id),
                "user_id": user_id,
                "weight": e.weight,
                "reason": [{"code": r.code, "score": r.score} for r in e.reasons],
            }
            for e in edges
        ]
        for start in range(0, len(rows), _EDGE_WRITE_BATCH):
            await self.db.execute(
                insert(ItemGraphEdge).values(rows[start : start + _EDGE_WRITE_BATCH])
            )

    async def _load_pieces(self, user_id: UUID) -> list[GraphPiece]:
        result = await self.db.execute(
            select(
                ItemGraphProfile.item_id,
                ClothingItem.type,
                ClothingItem.formality,
                ClothingItem.season,
                ClothingItem.pattern,
                ItemGraphProfile.lab_colors,
            )
            .join(ClothingItem, ClothingItem.id == ItemGraphProfile.item_id)
            .where(
                ItemGraphProfile.user_id == user_id,
                ClothingItem.status == ItemStatus.ready,
                ClothingItem.is_archived.is_(False),
            )
            .order_by(ItemGraphProfile.item_id)
        )
        return [piece_from_row(*row) for row in result.all()]

    async def load_graph(self, user_id: UUID) -> WardrobeGraph:
        """Grafo do usuário a partir do que está gravado, sem recalcular nenhuma aresta."""
        pieces = await self._load_pieces(user_id)
        rows = await self.db.execute(select(ItemGraphEdge).where(ItemGraphEdge.user_id == user_id))
        edges = [
            Edge(
                str(r.item_a_id),
                str(r.item_b_id),
                float(r.weight),
                tuple(Reason(x["code"], float(x["score"])) for x in r.reason),
            )
            for r in rows.scalars()
        ]
        return WardrobeGraph.from_stored(pieces, edges)

    async def usable_graph(
        self, user_id: UUID, exclude_ids: set[UUID] | None = None
    ) -> WardrobeGraph:
        """Como `load_graph`, sem as peças sujas (precisam lavar) e as excluídas."""
        graph = await self.load_graph(user_id)
        if not len(graph):
            return graph
        dirty = await self.db.execute(
            select(ClothingItem.id).where(
                ClothingItem.user_id == user_id, ClothingItem.needs_wash.is_(True)
            )
        )
        skip = {str(i) for i in dirty.scalars()} | {str(i) for i in (exclude_ids or ())}
        return graph.subgraph({p.id for p in graph.pieces} - skip) if skip else graph

    async def stats(self, user_id: UUID) -> dict[str, int]:
        eligible = await self.db.scalar(
            select(func.count())
            .select_from(ClothingItem)
            .where(
                ClothingItem.user_id == user_id,
                ClothingItem.status == ItemStatus.ready,
                ClothingItem.is_archived.is_(False),
                ClothingItem.type.in_(list(ITEM_ROLE)),
            )
        )
        profiled = await self.db.scalar(
            select(func.count())
            .select_from(ItemGraphProfile)
            .where(ItemGraphProfile.user_id == user_id)
        )
        edges = await self.db.scalar(
            select(func.count()).select_from(ItemGraphEdge).where(ItemGraphEdge.user_id == user_id)
        )
        return {
            "eligible_items": eligible or 0,
            "profiled_items": profiled or 0,
            "edges": edges or 0,
        }

    async def eligible_item_ids(self, user_id: UUID) -> list[UUID]:
        result = await self.db.execute(
            select(ClothingItem.id)
            .where(
                ClothingItem.user_id == user_id,
                ClothingItem.status == ItemStatus.ready,
                ClothingItem.is_archived.is_(False),
                ClothingItem.type.in_(list(ITEM_ROLE)),
            )
            .order_by(ClothingItem.id)
        )
        return list(result.scalars())

    async def stale_item_ids(self, limit: int) -> list[UUID]:
        """Peças sem perfil, com perfil de outra versão do motor ou mais novas que o perfil,
        e perfis de peças que deixaram de ser elegíveis (para serem removidos)."""
        eligible = and_(
            ClothingItem.status == ItemStatus.ready,
            ClothingItem.is_archived.is_(False),
            ClothingItem.type.in_(list(ITEM_ROLE)),
        )
        missing = await self.db.execute(
            select(ClothingItem.id)
            .outerjoin(ItemGraphProfile, ItemGraphProfile.item_id == ClothingItem.id)
            .where(
                eligible,
                or_(
                    ItemGraphProfile.item_id.is_(None),
                    ItemGraphProfile.engine_version != ENGINE_VERSION,
                    ItemGraphProfile.source_updated_at.is_(None),
                    ItemGraphProfile.source_updated_at < ClothingItem.updated_at,
                ),
            )
            .order_by(ClothingItem.id)
            .limit(limit)
        )
        ids = list(missing.scalars())
        if len(ids) < limit:
            gone = await self.db.execute(
                select(ItemGraphProfile.item_id)
                .join(ClothingItem, ClothingItem.id == ItemGraphProfile.item_id)
                .where(~eligible)
                .order_by(ItemGraphProfile.item_id)
                .limit(limit - len(ids))
            )
            ids.extend(gone.scalars())
        return ids
