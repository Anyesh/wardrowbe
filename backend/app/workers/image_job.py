import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import case, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.item import ClothingItem, ItemStatus
from app.services.image_service import ImageService
from app.services.item_service import IMAGE_PATH_COLUMNS, status_unless_archived
from app.workers.graph_sync import enqueue_graph_sync

logger = logging.getLogger(__name__)

ImagePaths = dict[str, str | None]
ImageWork = Callable[[ImagePaths], Awaitable[dict[str, Any]]]


def _owned_by_job(item_id: UUID, job_id: str):
    return (ClothingItem.id == item_id, ClothingItem.ai_job_id == job_id)


async def _start(db: AsyncSession, item_id: UUID, job_id: str) -> ImagePaths | None:
    row = (
        await db.execute(
            select(ClothingItem.ai_job_id, *IMAGE_PATH_COLUMNS)
            .where(ClothingItem.id == item_id)
            .with_for_update()
        )
    ).first()
    if row is None:
        raise LookupError(f"Item {item_id} not found")
    if row.ai_job_id != job_id:
        await db.commit()
        return None
    await db.execute(
        update(ClothingItem)
        .where(*_owned_by_job(item_id, job_id))
        .values(ai_started_at=datetime.now(UTC))
    )
    await db.commit()
    paths = row._asdict()
    del paths["ai_job_id"]
    return paths


async def _finish(db: AsyncSession, item_id: UUID, job_id: str, final_status: ItemStatus) -> None:
    await db.execute(
        update(ClothingItem)
        .where(*_owned_by_job(item_id, job_id))
        .values(
            status=status_unless_archived(final_status),
            processing_kind=None,
            ai_started_at=None,
            ai_job_id=None,
        )
    )
    await db.commit()


async def _fail(db: AsyncSession, item_id: UUID, job_id: str) -> None:
    # The kind stays on a failure so the grid labels and retries it as this image
    # job, and ai_raw_response/ai_failed_at stay untouched: writing ai_failed_at
    # would start a bogus AI retry cooldown.
    await db.execute(
        update(ClothingItem)
        .where(*_owned_by_job(item_id, job_id))
        .values(
            status=status_unless_archived(ItemStatus.error),
            processing_kind=case(
                (ClothingItem.is_archived.is_(True), None), else_=ClothingItem.processing_kind
            ),
            ai_started_at=None,
            ai_job_id=None,
        )
    )
    await db.commit()


async def run_image_job(
    db: AsyncSession,
    ctx: dict,
    item_id: str,
    final_status: str,
    label: str,
    work: ImageWork,
) -> dict:
    """Run one image job against the item its job id still owns.

    `work` gets the item's image paths and returns the columns of the files it
    wrote. They are written even if the item was cancelled meanwhile, but only
    while the item still shows the photo the job started from; otherwise the
    job's files are dropped. The status is set only while the item still carries
    this job's id, and an item archived during the job stays archived.
    """
    job_id = ctx["job_id"]
    item_uuid = UUID(item_id)
    try:
        try:
            started = await _start(db, item_uuid, job_id)
        except LookupError:
            logger.warning(f"Item {item_id} not found for {label} job")
            return {"status": "error", "error": "Item not found"}
        if started is None:
            logger.info(f"Skipping {label} for item {item_id}: its job was cancelled")
            return {"status": "cancelled", "item_id": item_id}

        try:
            written = await work(started)
        except Exception as e:
            logger.error(f"{label} failed for item {item_id}: {e}")
            await _fail(db, item_uuid, job_id)
            return {"status": "error", "error": str(e)}

        swapped = await db.execute(
            update(ClothingItem)
            .where(ClothingItem.id == item_uuid, ClothingItem.image_path == started["image_path"])
            .values(**written)
        )
        await _finish(db, item_uuid, job_id, ItemStatus(final_status))
        if swapped.rowcount:
            ImageService().delete_superseded(started, written)
        else:
            logger.info(f"Dropping {label} result for item {item_id}: its photo changed meanwhile")
            ImageService().delete_superseded(written, started)
        # A foto mudou, e com ela a cor que o grafo extrai dela.
        await enqueue_graph_sync(item_uuid, redis=ctx.get("redis"))
        return {"status": "success", "item_id": item_id}
    finally:
        await db.close()
