"""Creates one item from several photos of the same garment.

Photos the server can never accept are left out and reported. The rest are saved together or not at
all: the upload queue in the browser resends a group it got no answer for, so an item missing photos
because of a passing failure would be taken for a finished one.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from arq.connections import ArqRedis
from fastapi import UploadFile
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.item import ClothingItem, ItemImage
from app.schemas.item import BulkUploadErrorCode, BulkUploadResult, ItemCreate, ItemResponse
from app.services.image_service import ImageService
from app.services.item_service import ItemService
from app.utils.uploads import UploadTooLargeError, read_upload_within_limit
from app.workers.queues import TAGGING_QUEUE

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GroupPhoto:
    upload: UploadFile
    upload_key: str | None = None

    @property
    def filename(self) -> str:
        return self.upload.filename or "unknown.jpg"


@dataclass(frozen=True)
class _ReadPhoto:
    position: int
    photo: GroupPhoto
    content: bytes


def _failure(filename: str, error: str, code: BulkUploadErrorCode) -> BulkUploadResult:
    return BulkUploadResult(filename=filename, success=False, error=error, error_code=code)


async def queue_tagging(
    db: AsyncSession, redis: ArqRedis, item: ClothingItem, image_path: Path
) -> None:
    """Hand a committed item to the AI worker. A failure is logged, not raised: the item is saved,
    and the stale-item sweep marks it as failed so the user can ask for the analysis again."""
    try:
        job = await redis.enqueue_job(
            "tag_item_image", str(item.id), str(image_path), _queue_name=TAGGING_QUEUE
        )
        item.ai_job_id = job.job_id
        await db.commit()
        await db.refresh(item, attribute_names=["updated_at"])
        logger.info(f"Queued AI tagging for bulk item {item.id}")
    except Exception as e:
        logger.error(f"Failed to queue AI tagging for {item.id}: {e}")


class GroupedUpload:
    def __init__(
        self, db: AsyncSession, user_id: UUID, *, auto_tag: bool, redis: ArqRedis | None
    ) -> None:
        self.db = db
        self.user_id = user_id
        self.auto_tag = auto_tag
        self.redis = redis
        self.images = ImageService()
        self.items = ItemService(db)

    async def create(self, photos: Sequence[GroupPhoto]) -> list[BulkUploadResult]:
        """One result per photo, in order. The first usable photo becomes the main one."""
        # What earlier files of the request added is committed first, because undoing this group
        # rolls the whole session back.
        await self.db.commit()
        results: dict[int, BulkUploadResult] = {}
        readable = await self._read(photos, results)
        if readable:
            results.update(await self._save(readable))
        return [results[position] for position in range(len(photos))]

    async def _read(
        self, photos: Sequence[GroupPhoto], results: dict[int, BulkUploadResult]
    ) -> list[_ReadPhoto]:
        max_size_mb = get_settings().max_upload_size_mb
        readable = []
        for position, photo in enumerate(photos):
            try:
                content = await read_upload_within_limit(photo.upload, max_size_mb)
            except UploadTooLargeError as e:
                results[position] = _failure(photo.filename, str(e), "too_large")
                continue
            content_type = photo.upload.content_type or "application/octet-stream"
            if not self.images.validate_image(content, content_type):
                results[position] = _failure(
                    photo.filename,
                    "Invalid image format. Supported: JPEG, PNG, WebP, HEIC",
                    "unsupported_format",
                )
                continue
            readable.append(_ReadPhoto(position, photo, content))
        return readable

    async def _save(self, readable: list[_ReadPhoto]) -> dict[int, BulkUploadResult]:
        if existing := await self._already_uploaded(readable):
            return self._duplicates_of(existing, readable)

        results: dict[int, BulkUploadResult] = {}
        stored: list[tuple[_ReadPhoto, dict[str, str]]] = []
        item_id: UUID | None = None
        try:
            for read in readable:
                if not stored and await self._in_wardrobe(read):
                    results.update(self._main_is_a_duplicate(read, readable, results))
                    return results
                try:
                    paths = await self.images.process_and_store(
                        user_id=self.user_id,
                        image_data=read.content,
                        original_filename=read.photo.filename,
                    )
                except (ValueError, SyntaxError) as e:  # Pillow: SyntaxError for a damaged PNG
                    results[read.position] = _failure(read.photo.filename, str(e), "invalid_image")
                    continue
                stored.append((read, paths))
            if not stored:
                return results
            item = await self._add_item(stored)
            item_id = item.id
            # Before the job is queued, so the worker finds the item with all of its photos.
            await self.db.commit()
        except IntegrityError:
            # Only the upload_key constraint raises this here: another tab sent the same group and
            # won the race.
            await self._undo(stored)
            existing = await self._already_uploaded(readable)
            return results | self._duplicates_of(existing, [read for read, _ in stored])
        except Exception as e:
            logger.error(f"Error saving a group of {len(readable)} photos: {e}")
            saved = await self._undo(stored, item_id)
            if saved is None:
                return results | {
                    read.position: _failure(
                        read.photo.filename, "Failed to process image", "processing_failed"
                    )
                    for read in readable
                    if read.position not in results
                }
            item = saved

        await self.db.refresh(item, ["additional_images", "updated_at"])
        if self.auto_tag and self.redis:
            await queue_tagging(
                self.db, self.redis, item, self.images.get_image_path(item.image_path)
            )
        response = ItemResponse.model_validate(item)
        return results | {
            read.position: BulkUploadResult(
                filename=read.photo.filename, success=True, item=response
            )
            for read, _ in stored
        }

    async def _add_item(self, stored: list[tuple[_ReadPhoto, dict[str, str]]]) -> ClothingItem:
        main, main_paths = stored[0]
        item = await self.items.create(
            user_id=self.user_id,
            item_data=ItemCreate(type="unknown"),
            image_paths=main_paths,
            upload_key=main.photo.upload_key,
        )
        self.db.add_all(
            ItemImage(
                item_id=item.id,
                image_path=paths["image_path"],
                thumbnail_path=paths.get("thumbnail_path"),
                medium_path=paths.get("medium_path"),
                position=position,
            )
            for position, (_, paths) in enumerate(stored[1:])
        )
        await self.db.flush()
        if not self.auto_tag:
            item = await self.items.mark_pending(item, set_ready=True)
        return item

    async def _already_uploaded(self, photos: list[_ReadPhoto]) -> ClothingItem | None:
        for read in photos:
            if key := read.photo.upload_key:
                if existing := await self.items.find_by_upload_key(self.user_id, key):
                    return existing
        return None

    async def _in_wardrobe(self, read: _ReadPhoto) -> bool:
        try:
            image_hash = self.images.compute_phash(read.content, read.photo.filename)
        except Exception as e:
            logger.warning(f"Failed to check duplicate for {read.photo.filename}: {e}")
            return False
        return await self.items.find_duplicate_by_hash(self.user_id, image_hash) is not None

    async def _undo(
        self, stored: list[tuple[_ReadPhoto, dict[str, str]]], item_id: UUID | None = None
    ) -> ClothingItem | None:
        """Take back what was stored, unless the item turns out to be saved, which returns it.

        A commit whose answer got lost can still have reached the database. If that cannot be
        checked this raises and keeps the files, because an item without its files is worse than
        files without an item.
        """
        await self.db.rollback()
        if item_id and (saved := await self.items.get_by_id(item_id, self.user_id)):
            return saved
        for _, paths in stored:
            self.images.delete_images(
                {name: path for name, path in paths.items() if name != "image_hash"}
            )
        return None

    @staticmethod
    def _main_is_a_duplicate(
        main: _ReadPhoto, readable: list[_ReadPhoto], results: dict[int, BulkUploadResult]
    ) -> dict[int, BulkUploadResult]:
        return {
            read.position: _failure(
                read.photo.filename, "Duplicate image - already exists in wardrobe", "duplicate"
            )
            if read is main
            else _failure(
                read.photo.filename,
                "The main photo of this item already exists in wardrobe",
                "main_photo_duplicate",
            )
            for read in readable
            if read.position not in results
        }

    @staticmethod
    def _duplicates_of(
        existing: ClothingItem | None, photos: list[_ReadPhoto]
    ) -> dict[int, BulkUploadResult]:
        response = ItemResponse.model_validate(existing) if existing else None
        return {
            read.position: BulkUploadResult(
                filename=read.photo.filename,
                success=True,
                item=response,
                duplicate=True,
                existing_item_id=existing.id if existing else None,
            )
            for read in photos
        }
