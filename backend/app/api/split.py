import asyncio
import logging
from typing import Annotated
from uuid import UUID

from arq import create_pool
from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, update

from app.config import get_settings
from app.database import DbSession
from app.models.item import ClothingItem, ItemStatus
from app.models.preference import UserPreference
from app.models.user import User
from app.schemas.item import ItemCreate
from app.services.ai_service import AIDisabledError, AIService, require_internal_ai
from app.services.image_service import ImageService
from app.services.item_service import IMAGE_PATH_COLUMNS, ItemService
from app.services.object_store import get_object_store
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException, http_error
from app.utils.rate_limit import rate_limit_by_user
from app.workers.queues import TAGGING_QUEUE
from app.workers.settings import get_redis_settings

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/items", tags=["Items"])

MAX_SPLIT_BOXES = 8
MIN_BOX_SIDE = 0.02
SPLIT_ARCHIVE_REASON = "split"


class GarmentBox(BaseModel):
    """A box as fractions (0-1) of the photo's width and height."""

    left: float = Field(ge=0, lt=1)
    top: float = Field(ge=0, lt=1)
    width: float = Field(ge=MIN_BOX_SIDE, le=1)
    height: float = Field(ge=MIN_BOX_SIDE, le=1)

    @model_validator(mode="after")
    def _inside_the_photo(self) -> "GarmentBox":
        # A hair over 1 is rounding from a drag handle at the photo's edge, not a real overflow.
        if self.left + self.width > 1.001 or self.top + self.height > 1.001:
            raise ValueError("The box extends outside the photo")
        return self


class DetectedGarmentResponse(GarmentBox):
    type: str
    colors: list[str] = []


class DetectGarmentsResponse(BaseModel):
    garments: list[DetectedGarmentResponse]


class SplitBox(GarmentBox):
    create_new: bool = Field(
        default=True,
        description="False crops the item's own photo to this box instead of making a new item",
    )


class SplitRequest(BaseModel):
    boxes: list[SplitBox] = Field(min_length=1, max_length=MAX_SPLIT_BOXES)

    @model_validator(mode="after")
    def _one_photo_for_the_item(self) -> "SplitRequest":
        if sum(not box.create_new for box in self.boxes) > 1:
            raise ValueError("Only one box can become the item's own photo")
        return self


class SplitResponse(BaseModel):
    source_id: UUID
    item_ids: list[UUID]


async def _owned_item(item_service: ItemService, item_id: UUID, user: User) -> ClothingItem:
    item = await item_service.get_by_id(item_id, user.id)
    if item is None:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")
    return item


def _image_not_found() -> CodedHTTPException:
    return CodedHTTPException(status.HTTP_404_NOT_FOUND, "IMAGE_NOT_FOUND", "Image not found")


@router.post("/{item_id}/detect-garments", response_model=DetectGarmentsResponse)
async def detect_garments(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> DetectGarmentsResponse:
    """Find the garments in an item's photo and where they are. Writes nothing."""
    item = await _owned_item(ItemService(db), item_id, current_user)
    try:
        require_internal_ai("vision")
    except AIDisabledError as e:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "AI_VISION_DISABLED", "AI vision is disabled"
        ) from e
    await rate_limit_by_user(current_user.id, "detect-garments", max_requests=10, window_seconds=60)

    try:
        image = await asyncio.to_thread(get_object_store().read, item.image_path)
    except FileNotFoundError as e:
        raise _image_not_found() from e

    ai_endpoints = (
        await db.execute(
            select(UserPreference.ai_endpoints).where(UserPreference.user_id == current_user.id)
        )
    ).scalar_one_or_none()
    try:
        garments = await AIService(endpoints=ai_endpoints).detect_garments(image)
    except Exception as e:
        logger.error(f"Garment detection failed for item {item_id}: {e}")
        raise CodedHTTPException(
            status.HTTP_502_BAD_GATEWAY, "AI_UNREACHABLE", "The AI service could not be reached"
        ) from e

    return DetectGarmentsResponse(
        garments=[
            DetectedGarmentResponse(
                type=g.type,
                colors=g.colors,
                left=g.left,
                top=g.top,
                width=g.width,
                height=g.height,
            )
            for g in garments
        ]
    )


@router.post("/{item_id}/split", response_model=SplitResponse, status_code=status.HTTP_201_CREATED)
async def split_item(
    item_id: UUID,
    body: SplitRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> SplitResponse:
    """Make one new item from each box on an item's photo, then archive the original.

    A box with `create_new` off becomes the item's own photo instead: the item keeps its name
    and details, is not analysed again and is not archived. The uncropped photo is kept as the
    original to restore.

    All or nothing: if any crop fails, the crops already stored are removed and nothing changes.
    An archived original is hidden, never deleted. Crops skip the duplicate check, since
    garments that look alike (a white tee and a cream one) are the point.
    """
    # Held until the split commits, so a second split of the same photo waits here and then
    # sees it archived, and a rotate or background-removal job cannot rewrite it mid-crop.
    locked = (
        await db.execute(
            select(
                ClothingItem.is_archived,
                ClothingItem.status,
                ClothingItem.processing_kind,
                *IMAGE_PATH_COLUMNS,
            )
            .where(ClothingItem.id == item_id, ClothingItem.user_id == current_user.id)
            .with_for_update()
        )
    ).one_or_none()
    if locked is None:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")
    if locked.is_archived:
        raise CodedHTTPException(status.HTTP_409_CONFLICT, "SOURCE_ARCHIVED", "Item is archived")
    if locked.status == ItemStatus.processing and locked.processing_kind is not None:
        raise CodedHTTPException(
            status.HTTP_409_CONFLICT, "SOURCE_BUSY", "The photo is still being edited"
        )

    image_service = ImageService()
    try:
        image = await asyncio.to_thread(image_service.store.read, locked.image_path)
    except FileNotFoundError as e:
        raise _image_not_found() from e

    item_service = ItemService(db)
    source = await _owned_item(item_service, item_id, current_user)
    stored: list[dict[str, str]] = []
    created: list[ClothingItem] = []
    committing = False
    own_photo: dict[str, str] | None = None
    try:
        for box in body.boxes:
            try:
                crop = await asyncio.to_thread(
                    image_service.crop_image,
                    image,
                    box.left,
                    box.top,
                    box.width,
                    box.height,
                )
                paths = await image_service.process_and_store(
                    user_id=current_user.id, image_data=crop, original_filename="split.jpg"
                )
            except ValueError as e:
                raise http_error(status.HTTP_400_BAD_REQUEST, e, "IMAGE_PROCESSING_FAILED") from e
            stored.append(paths)
            if not box.create_new:
                own_photo = paths
                continue
            created.append(
                await item_service.create(
                    user_id=current_user.id,
                    item_data=ItemCreate(type="unknown"),
                    image_paths=paths,
                )
            )
        if own_photo is None:
            await item_service.archive(source, SPLIT_ARCHIVE_REASON)
        else:
            own_photo = {
                **own_photo,
                "original_image_path": locked.original_image_path or locked.image_path,
            }
            await db.execute(
                update(ClothingItem).where(ClothingItem.id == item_id).values(**own_photo)
            )
        committing = True
        await db.commit()
    except (Exception, asyncio.CancelledError) as exc:
        # A cancelled commit may already have published the photos.
        if committing and isinstance(exc, asyncio.CancelledError):
            raise
        await db.rollback()
        for paths in stored:
            await asyncio.to_thread(image_service.delete_images, paths)
        raise

    if own_photo is not None:
        await asyncio.to_thread(image_service.delete_superseded, locked._asdict(), own_photo)
    if created:
        await _start_tagging(db, item_service, created)
    return SplitResponse(source_id=source.id, item_ids=[i.id for i in created])


async def _start_tagging(
    db: DbSession,
    item_service: ItemService,
    items: list[ClothingItem],
) -> None:
    """Queue normal AI tagging for each new item (or mark them ready when AI vision is off)."""
    if not settings.effective_ai_vision_enabled:
        for item in items:
            await item_service.mark_pending(item, set_ready=True)
        await db.commit()
        return

    try:
        redis = await create_pool(get_redis_settings())
    except Exception as e:
        logger.error(f"Failed to connect to Redis to tag split items: {e}")
        return
    try:
        for item in items:
            try:
                job = await redis.enqueue_job(
                    "tag_item_image",
                    str(item.id),
                    item.image_path,
                    _queue_name=TAGGING_QUEUE,
                )
                item.ai_job_id = job.job_id
                await db.commit()
            except Exception as e:
                logger.error(f"Failed to queue tagging for split item {item.id}: {e}")
    finally:
        await redis.aclose()
