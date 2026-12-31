import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from arq import create_pool
from arq.jobs import Job
from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.pagination import PaginationParams
from app.config import get_settings
from app.database import DbSession
from app.models.item import (
    ClothingItem,
    ItemHistory,
    ItemImage,
    ItemStatus,
    ProcessingKind,
    TaggedBy,
    TaggingStatus,
)
from app.models.outfit import Outfit, OutfitItem
from app.models.user import User
from app.schemas.item import (
    USER_TAG_KEYS,
    AnalysisCompletion,
    AnalysisFailure,
    AnalysisInProgress,
    ArchiveRequest,
    BulkAnalyzeRequest,
    BulkAnalyzeResponse,
    BulkCancelAnalysisRequest,
    BulkCancelAnalysisResponse,
    BulkDeleteRequest,
    BulkDeleteResponse,
    BulkMoveRequest,
    BulkMoveResponse,
    BulkRemoveBackgroundRequest,
    BulkRemoveBackgroundResponse,
    BulkRotateRequest,
    BulkRotateResponse,
    BulkSelectionRequest,
    BulkUploadResponse,
    BulkUploadResult,
    ItemCreate,
    ItemExportRequest,
    ItemFilter,
    ItemImageResponse,
    ItemListResponse,
    ItemResponse,
    ItemUpdate,
    LogWashRequest,
    LogWearRequest,
    RemoveBackgroundQueuedResponse,
    RemoveBackgroundRequest,
    ReorderImagesRequest,
    TaggingProgressResponse,
    WashHistoryResponse,
    failure_reason,
)
from app.services.export_service import ExportService, ExportTooLargeError
from app.services.grouped_upload import GroupedUpload, GroupPhoto, queue_tagging
from app.services.home_service import ClosetNotFoundError, HomeNotFoundError, HomeService
from app.services.image_service import ImageService
from app.services.item_service import ImageJobClaim, ItemService, TagVocabularyError
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException, CodedValueError, http_error
from app.utils.rate_limit import rate_limit_by_user
from app.utils.signed_urls import sign_optional
from app.utils.timezone import (
    WashDateInFutureError,
    WornDateInFutureError,
    get_user_today,
    resolve_wash_date,
    resolve_worn_date,
)
from app.utils.uploads import UploadTooLargeError, read_upload_within_limit
from app.workers.queues import IMAGE_QUEUE, TAGGING_QUEUE, queue_for_kind
from app.workers.settings import get_redis_settings

logger = logging.getLogger(__name__)
settings = get_settings()

MAX_ADDITIONAL_IMAGES = 4

router = APIRouter(prefix="/items", tags=["Items"])

RECENT_ANALYSIS_LIMIT = 10

TAG_WRITEBACK_FIELDS = {"type", "subtype", "colors", "primary_color", "tags"}
_EMPTY_TAG_VALUES = (None, "", [], {})


def _has_tag_content(field: str, value: Any) -> bool:
    if field == "tags" and isinstance(value, dict):
        return any(v not in _EMPTY_TAG_VALUES for k, v in value.items() if k not in USER_TAG_KEYS)
    return value not in _EMPTY_TAG_VALUES


async def _resolve_bulk_item_ids(
    item_service: ItemService,
    user_id: UUID,
    request: BulkSelectionRequest,
    action: str,
) -> tuple[list[UUID], UUID | None, bool]:
    """Resolve one bulk request into at most max_bulk_action_count item ids.

    An explicit id list is the caller's to chunk, so an oversized one is
    rejected with the limit in the message. A select_all cannot be chunked by
    the client, which holds filters rather than ids, so it is walked here: one
    row beyond the cap is fetched to decide has_more without a second query.
    """
    limit = settings.max_bulk_action_count

    if not request.select_all:
        item_ids = request.item_ids or []
        if len(item_ids) > limit:
            raise CodedHTTPException(
                status.HTTP_400_BAD_REQUEST,
                "BULK_ACTION_LIMIT_EXCEEDED",
                f"Maximum {limit} items per bulk action",
                {"limit": limit},
            )
        return item_ids, None, False

    item_ids = await item_service.get_ids_by_filter(
        user_id=user_id,
        filters=request.filters,
        excluded_ids=list(request.excluded_ids) if request.excluded_ids else None,
        after_id=request.after_id,
        limit=limit + 1,
    )

    has_more = len(item_ids) > limit
    item_ids = item_ids[:limit]
    next_cursor = item_ids[-1] if has_more and item_ids else None
    logger.info(f"Bulk {action} select_all: {len(item_ids)} items, has_more={has_more}")
    return item_ids, next_cursor, has_more


def _refuse_archived(item: ClothingItem) -> None:
    if item.is_archived:
        raise CodedHTTPException(status.HTTP_409_CONFLICT, "ITEM_ARCHIVED", "Item is archived")


async def _read_image_or_413(image: UploadFile) -> bytes:
    try:
        return await read_upload_within_limit(image, settings.max_upload_size_mb)
    except UploadTooLargeError as e:
        raise http_error(status.HTTP_413_CONTENT_TOO_LARGE, e, "IMAGE_TOO_LARGE") from None


@router.get("", response_model=ItemListResponse)
async def list_items(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    pagination: Annotated[PaginationParams, Depends()],
    type: str | None = None,
    subtype: str | None = None,
    colors: str | None = None,
    status: str | None = None,
    tagging_status: str | None = None,
    favorite: bool | None = None,
    needs_wash: bool | None = None,
    is_archived: bool = False,
    search: str | None = None,
    home_id: UUID | None = None,
    closet_id: UUID | None = None,
    sort_by: str | None = None,
    sort_order: str = "desc",
) -> ItemListResponse:
    color_list = colors.split(",") if colors else None

    filters = ItemFilter(
        type=type,
        subtype=subtype,
        colors=color_list,
        status=status or None,
        tagging_status=tagging_status or None,
        favorite=favorite,
        needs_wash=needs_wash,
        is_archived=is_archived,
        search=search,
        home_id=home_id,
        closet_id=closet_id,
        sort_by=sort_by,
        sort_order=sort_order,
    )

    item_service = ItemService(db)
    items, total = await item_service.get_list(
        user_id=current_user.id,
        filters=filters,
        page=pagination.page,
        page_size=pagination.page_size,
    )

    return ItemListResponse(
        items=[ItemResponse.model_validate(item) for item in items],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
        has_more=pagination.has_more(total),
    )


@router.post("", response_model=ItemResponse, status_code=status.HTTP_201_CREATED)
async def create_item(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    image: UploadFile = File(...),
    type: str | None = Form(None),  # Optional - AI will detect if not provided
    subtype: str | None = Form(None),
    name: str | None = Form(None),
    brand: str | None = Form(None),
    notes: str | None = Form(None),
    purchase_date: date | None = Form(None),
    purchase_price: Decimal | None = Form(None, ge=0, max_digits=10, decimal_places=2),
    secondhand: bool = Form(False),
    colors: str | None = Form(None),
    primary_color: str | None = Form(None),
    favorite: bool = Form(False),
    skip_ai: bool = Form(False),
) -> ItemResponse:
    item_data = ItemCreate(
        type=type or "unknown",
        subtype=subtype,
        name=name,
        brand=brand,
        notes=notes,
        purchase_date=purchase_date,
        purchase_price=purchase_price,
        secondhand=secondhand,
        colors=colors.split(",") if colors else None,
        primary_color=primary_color,
        favorite=favorite,
    )

    # Validate and process image
    image_service = ImageService()
    item_service = ItemService(db)

    content = await _read_image_or_413(image)
    content_type = image.content_type or "application/octet-stream"

    if not image_service.validate_image(content, content_type):
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "INVALID_IMAGE",
            "Invalid image file. Supported formats: JPEG, PNG, WebP, HEIC",
        )

    # Compute hash and check for duplicates BEFORE storing
    try:
        image_hash = image_service.compute_phash(content, image.filename or "upload.jpg")
        existing = await item_service.find_duplicate_by_hash(current_user.id, image_hash)
        if existing:
            raise CodedHTTPException(
                status.HTTP_409_CONFLICT,
                "DUPLICATE_ITEM",
                f"Duplicate image detected. This item already exists in your wardrobe (ID: {existing.id})",
            )
    except CodedHTTPException:
        raise
    except Exception as e:
        logger.warning(f"Failed to compute image hash: {e}")
        # Continue without duplicate check if hash computation fails

    # Process and store image
    try:
        image_paths = await image_service.process_and_store(
            user_id=current_user.id,
            image_data=content,
            original_filename=image.filename or "upload.jpg",
        )
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INVALID_IMAGE") from None

    item = await item_service.create(
        user_id=current_user.id,
        item_data=item_data,
        image_paths=image_paths,
    )

    do_auto_tag = settings.effective_ai_vision_enabled and not skip_ai

    if do_auto_tag:
        # Commit before enqueuing: the worker runs in another process on its own
        # connection, so a job handed over while this transaction is still open
        # dequeues against a row it cannot see.
        await db.commit()
        try:
            redis = await create_pool(get_redis_settings())
            try:
                full_image_path = str(image_service.get_image_path(image_paths["image_path"]))
                job = await redis.enqueue_job(
                    "tag_item_image",
                    str(item.id),
                    full_image_path,
                    _queue_name=TAGGING_QUEUE,
                )
                item.ai_job_id = job.job_id
                await db.commit()
                await db.refresh(item, attribute_names=["updated_at"])
                logger.info(f"Queued AI tagging job for item {item.id}")
            finally:
                await redis.aclose()
        except Exception as e:
            logger.error(f"Failed to queue AI tagging job: {e}")
    else:
        item = await item_service.mark_pending(item, set_ready=True)

    return ItemResponse.model_validate(item)


def _upload_units(count: int, group_keys: list[str] | None) -> list[list[int]]:
    """Positions of the files that become one item, in the order of each item's first file."""
    if group_keys is None:
        return [[position] for position in range(count)]
    if len(group_keys) != count:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "UPLOAD_KEYS_MISMATCH",
            "group_keys must have the same length as images",
        )
    units: dict[str | int, list[int]] = {}
    for position, key in enumerate(group_keys):
        units.setdefault(key or position, []).append(position)
    if any(len(unit) > 1 + MAX_ADDITIONAL_IMAGES for unit in units.values()):
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "MAX_ADDITIONAL_IMAGES",
            f"Maximum of {MAX_ADDITIONAL_IMAGES} additional images per item",
            {"limit": MAX_ADDITIONAL_IMAGES},
        )
    return list(units.values())


@router.post("/bulk", response_model=BulkUploadResponse, status_code=status.HTTP_201_CREATED)
async def bulk_create_items(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    images: list[UploadFile] = File(..., description="Multiple image files to upload"),
    skip_ai: bool = Form(False),
    upload_keys: list[str] | None = Form(
        None,
        description="Optional per-file idempotency keys, same order/length as images. "
        "Used by the durable upload queue so a retried chunk cannot create a "
        "duplicate item for a file already accepted.",
    ),
    group_keys: list[str] | None = Form(
        None,
        description="Optional per-file group, same order/length as images. Files sharing a "
        "non-empty key are photos of one garment and become one item: the first is its main "
        "photo, the rest its extra photos. A passing failure saves none of them, so the whole group "
        "can be sent again.",
    ),
) -> BulkUploadResponse:
    units = _upload_units(len(images), group_keys)
    # A group cannot be sent in parts, so one on its own is accepted whatever the limit.
    if len(images) > settings.max_bulk_upload_count and len(units) > 1:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "BULK_LIMIT_EXCEEDED",
            f"Maximum {settings.max_bulk_upload_count} images per bulk upload",
            {"limit": settings.max_bulk_upload_count},
        )

    if len(images) == 0:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST, "IMAGE_REQUIRED", "At least one image is required"
        )

    if upload_keys is not None and len(upload_keys) != len(images):
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "UPLOAD_KEYS_MISMATCH",
            "upload_keys must have the same length as images",
        )

    image_service = ImageService()
    item_service = ItemService(db)
    results: list[BulkUploadResult] = []
    successful = 0
    failed = 0
    # Captured once: a rollback later in this request (the upload_key conflict
    # branch) expires every ORM object the session has touched, including
    # current_user. Accessing current_user.id after that point would trigger a
    # synchronous lazy-reload outside the async context and crash with
    # MissingGreenlet - use this plain value everywhere instead.
    user_id = current_user.id

    do_auto_tag = settings.effective_ai_vision_enabled and not skip_ai

    redis = None
    if do_auto_tag:
        try:
            redis = await create_pool(get_redis_settings())
        except Exception as e:
            logger.error(f"Failed to connect to Redis for bulk upload: {e}")

    try:
        grouped = GroupedUpload(db, user_id, auto_tag=do_auto_tag, redis=redis)
        for unit in units:
            if len(unit) > 1:
                group_results = await grouped.create(
                    [
                        GroupPhoto(images[idx], upload_keys[idx] if upload_keys else None)
                        for idx in unit
                    ]
                )
                results.extend(group_results)
                successful += sum(result.success for result in group_results)
                failed += sum(not result.success for result in group_results)
                continue

            idx = unit[0]
            upload_file = images[idx]
            filename = upload_file.filename or "unknown.jpg"
            upload_key = upload_keys[idx] if upload_keys is not None else None

            try:
                # Fast path: this exact queued upload already succeeded (a retried
                # chunk from the durable upload queue). Skip re-reading/re-storing
                # the file entirely - the DB unique constraint below is the
                # correctness backstop for the race this can't close on its own.
                if upload_key is not None:
                    existing_by_key = await item_service.find_by_upload_key(user_id, upload_key)
                    if existing_by_key:
                        results.append(
                            BulkUploadResult(
                                filename=filename,
                                success=True,
                                item=ItemResponse.model_validate(existing_by_key),
                                duplicate=True,
                                existing_item_id=existing_by_key.id,
                            )
                        )
                        successful += 1
                        continue

                # Read and validate image
                try:
                    content = await read_upload_within_limit(
                        upload_file, settings.max_upload_size_mb
                    )
                except UploadTooLargeError as e:
                    results.append(
                        BulkUploadResult(
                            filename=filename, success=False, error=str(e), error_code="too_large"
                        )
                    )
                    failed += 1
                    continue
                content_type = upload_file.content_type or "application/octet-stream"

                if not image_service.validate_image(content, content_type):
                    results.append(
                        BulkUploadResult(
                            filename=filename,
                            success=False,
                            error="Invalid image format. Supported: JPEG, PNG, WebP, HEIC",
                            error_code="unsupported_format",
                        )
                    )
                    failed += 1
                    continue

                # Check for duplicates BEFORE storing
                try:
                    image_hash = image_service.compute_phash(content, filename)
                    existing = await item_service.find_duplicate_by_hash(user_id, image_hash)
                    if existing:
                        results.append(
                            BulkUploadResult(
                                filename=filename,
                                success=False,
                                error="Duplicate image - already exists in wardrobe",
                                error_code="duplicate",
                            )
                        )
                        failed += 1
                        continue
                except Exception as e:
                    logger.warning(f"Failed to check duplicate for {filename}: {e}")
                    # Continue without duplicate check

                # Process and store image
                image_paths = await image_service.process_and_store(
                    user_id=user_id,
                    image_data=content,
                    original_filename=filename,
                )

                # Create item with unknown type (AI will detect)
                item_data = ItemCreate(type="unknown")
                item = await item_service.create(
                    user_id=user_id,
                    item_data=item_data,
                    image_paths=image_paths,
                    upload_key=upload_key,
                )

                if not do_auto_tag:
                    item = await item_service.mark_pending(item, set_ready=True)
                elif redis:
                    # Commit per item before handing the job over. Batching the
                    # commit to the end of the loop leaves every row invisible to
                    # the worker for the whole upload, which strands the batch in
                    # `processing` whenever the AI is fast enough to win the race.
                    await db.commit()
                    await queue_tagging(
                        db, redis, item, image_service.get_image_path(image_paths["image_path"])
                    )

                results.append(
                    BulkUploadResult(
                        filename=filename,
                        success=True,
                        item=ItemResponse.model_validate(item),
                    )
                )
                successful += 1

            except ValueError as e:
                results.append(
                    BulkUploadResult(
                        filename=filename,
                        success=False,
                        error=str(e),
                        error_code="invalid_image",
                    )
                )
                failed += 1
            except IntegrityError:
                # Only raised by the upload_key unique constraint on this table -
                # a concurrent request (a re-entrant/multi-tab drain retry) won the
                # race and already created the item for this exact queued upload.
                # A flush-level integrity error poisons the session for the rest of
                # this request, so it must be rolled back before the loop continues,
                # and the files this iteration already wrote need cleanup or every
                # retry of the same race leaks orphaned images on disk.
                await db.rollback()
                image_service.delete_images(image_paths)
                existing_by_key = (
                    await item_service.find_by_upload_key(user_id, upload_key)
                    if upload_key is not None
                    else None
                )
                results.append(
                    BulkUploadResult(
                        filename=filename,
                        success=True,
                        item=ItemResponse.model_validate(existing_by_key)
                        if existing_by_key
                        else None,
                        duplicate=True,
                        existing_item_id=existing_by_key.id if existing_by_key else None,
                    )
                )
                successful += 1
            except Exception as e:
                logger.error(f"Error processing {filename}: {e}")
                results.append(
                    BulkUploadResult(
                        filename=filename,
                        success=False,
                        error="Failed to process image",
                        error_code="processing_failed",
                    )
                )
                failed += 1
    finally:
        if redis:
            await redis.aclose()

    # Each unit added one result per file, so back in file order the client can match them up.
    positions = [idx for unit in units for idx in unit]
    by_position = dict(zip(positions, results, strict=True))
    return BulkUploadResponse(
        total=len(images),
        successful=successful,
        failed=failed,
        results=[by_position[idx] for idx in range(len(images))],
    )


def _delete_item_files(image_service: ImageService, item: ClothingItem) -> None:
    image_service.delete_images({"original_backup_path": item.original_image_path})
    for photo in (item, *item.additional_images):
        image_service.delete_images(
            {
                "image_path": photo.image_path,
                "medium_path": photo.medium_path,
                "thumbnail_path": photo.thumbnail_path,
            }
        )


@router.post("/bulk/delete", response_model=BulkDeleteResponse)
async def bulk_delete_items(
    request: BulkDeleteRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> BulkDeleteResponse:
    item_service = ItemService(db)
    image_service = ImageService()
    deleted = 0
    failed = 0
    errors: list[str] = []

    # Get item IDs to delete
    item_ids, next_cursor, has_more = await _resolve_bulk_item_ids(
        item_service, current_user.id, request, "delete"
    )

    for item_id in item_ids:
        try:
            item = await item_service.get_by_id(item_id, current_user.id)
            if not item:
                errors.append(f"Item {item_id} not found or not owned by user")
                failed += 1
                continue

            _delete_item_files(image_service, item)
            await item_service.delete(item)
            deleted += 1
        except Exception as e:
            logger.error(f"Failed to delete item {item_id}: {e}")
            errors.append(f"Failed to delete item {item_id}")
            failed += 1

    return BulkDeleteResponse(
        deleted=deleted,
        failed=failed,
        errors=errors,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.post("/bulk/move", response_model=BulkMoveResponse)
async def bulk_move_items(
    request: BulkMoveRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> BulkMoveResponse:
    """Move items to a home, and optionally to one of its closets."""
    item_ids, next_cursor, has_more = await _resolve_bulk_item_ids(
        ItemService(db), current_user.id, request, "move"
    )
    try:
        moved = await HomeService(db).move_items(
            current_user.id, item_ids, request.home_id, request.closet_id
        )
    except HomeNotFoundError as e:
        raise http_error(status.HTTP_404_NOT_FOUND, e, "HOME_NOT_FOUND") from None
    except ClosetNotFoundError as e:
        raise http_error(status.HTTP_404_NOT_FOUND, e, "CLOSET_NOT_FOUND") from None
    return BulkMoveResponse(
        moved=moved,
        failed=len(set(item_ids)) - moved,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.post("/bulk/analyze", response_model=BulkAnalyzeResponse)
async def bulk_analyze_items(
    request: BulkAnalyzeRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> BulkAnalyzeResponse:
    item_service = ItemService(db)
    queued = 0
    failed = 0
    errors: list[str] = []

    # Get item IDs to analyze
    item_ids, next_cursor, has_more = await _resolve_bulk_item_ids(
        item_service, current_user.id, request, "analyze"
    )

    # Collect valid items first
    items_to_process = []
    for item_id in item_ids:
        item = await item_service.get_by_id(item_id, current_user.id)
        if not item:
            errors.append(f"Item {item_id} not found or not owned by user")
            failed += 1
            continue
        items_to_process.append(item)

    archived_count = sum(1 for item in items_to_process if item.is_archived)
    items_to_process = [item for item in items_to_process if not item.is_archived]

    if not settings.effective_ai_vision_enabled:
        for item in items_to_process:
            item.status = ItemStatus.ready
            item.tagging_status = TaggingStatus.pending
            item.tagged_by = None
            item.tagged_at = None
        await db.commit()
        return BulkAnalyzeResponse(
            queued=0,
            failed=failed,
            skipped=archived_count,
            errors=errors,
            next_cursor=next_cursor,
            has_more=has_more,
        )

    # Items already processing with a live job are skipped, not re-queued - a
    # double-submit must not orphan the first job or race its ai_started_at
    # write. An item stuck `processing` with no job (a previously-failed
    # enqueue) is not considered "already processing" and gets a fresh job.
    already_processing_ids = {
        item.id
        for item in items_to_process
        if item.status == ItemStatus.processing and item.ai_job_id
    }
    # Error-status items go through the same cooldown gate as the single-item
    # retry endpoint - deliberately NOT folded into `already_processing_ids`,
    # since the reasons differ (a live job vs. a cooldown) and the response
    # must report them separately (see `cooldown` below).
    error_candidates = [
        item
        for item in items_to_process
        if item.id not in already_processing_ids and item.status == ItemStatus.error
    ]
    to_queue = [
        item
        for item in items_to_process
        if item.id not in already_processing_ids and item.status != ItemStatus.error
    ]
    skipped = len(already_processing_ids) + archived_count

    # Batched atomic claim - one round trip, not one UPDATE per item - for every
    # error-status candidate at once. Unclaimed candidates still genuinely in
    # `error` and within cooldown are reported honestly instead of silently
    # dropped or mislabeled as "already processing".
    claimed_job_ids: dict[UUID, str] = {}
    cooldown_count = 0
    cooldown_retry_after: int | None = None
    if error_candidates:
        claimed_job_ids, cooling_down = await item_service.claim_error_items_for_retry(
            [item.id for item in error_candidates], settings.ai_retry_cooldown_seconds
        )
        cooldown_count = len(cooling_down)
        if cooling_down:
            cooldown_retry_after = max(cooling_down.values())
        await db.commit()

    for item in to_queue:
        item.status = ItemStatus.processing
        item.ai_started_at = None
        item.processing_kind = None
    await db.commit()

    # Unified enqueue worklist: regular to_queue items get an arq-assigned job
    # id (read back after enqueue); claimed error items already have their job
    # id atomically assigned by the claim above and must reuse it via `_job_id`
    # (see the single-item retry endpoint for why - it closes the same
    # ai_job_id-ambiguity window this claim mechanism exists to prevent).
    to_enqueue: list[tuple[ClothingItem, str | None]] = [(item, None) for item in to_queue]
    to_enqueue += [
        (item, claimed_job_ids[item.id]) for item in error_candidates if item.id in claimed_job_ids
    ]

    # Queue AI jobs
    redis = None
    try:
        redis = await create_pool(get_redis_settings())
    except Exception as e:
        logger.error(f"Failed to connect to Redis for bulk analyze: {e}")
        # Roll back status changes for items this call actually touched - not the
        # full item list, or a transient outage would error out items that were
        # already processing with a live job untouched by this request.
        for item in to_queue:
            item.status = ItemStatus.error
        await db.commit()
        for item, job_id in to_enqueue:
            if job_id is not None:
                # Infra failure, not an AI failure - release without starting a
                # fresh cooldown (mirrors the single-item retry endpoint).
                await item_service.release_failed_claim(item.id, job_id)
        await db.commit()
        raise CodedHTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "JOB_QUEUE_UNAVAILABLE",
            "Failed to connect to job queue",
        ) from None

    image_service = ImageService()
    try:
        for item, job_id in to_enqueue:
            try:
                full_image_path = str(image_service.get_image_path(item.image_path))
                job = await redis.enqueue_job(
                    "tag_item_image",
                    str(item.id),
                    full_image_path,
                    _job_id=job_id,
                    _queue_name=TAGGING_QUEUE,
                )
                if job is None:
                    raise RuntimeError("enqueue_job returned None")
                if job_id is None:
                    item.ai_job_id = job.job_id
                logger.info(f"Queued AI re-analysis for item {item.id}")
                queued += 1
            except Exception as e:
                logger.error(f"Failed to queue AI analysis for {item.id}: {e}")
                errors.append(f"Failed to queue analysis for item {item.id}")
                if job_id is not None:
                    await item_service.release_failed_claim(item.id, job_id)
                else:
                    item.status = ItemStatus.error
                failed += 1

        await db.commit()
    finally:
        if redis:
            await redis.aclose()

    return BulkAnalyzeResponse(
        queued=queued,
        failed=failed,
        skipped=skipped,
        cooldown=cooldown_count,
        retry_after_seconds=cooldown_retry_after,
        errors=errors,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.post("/bulk/cancel-analysis", response_model=BulkCancelAnalysisResponse)
async def bulk_cancel_analysis(
    request: BulkCancelAnalysisRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> BulkCancelAnalysisResponse:
    item_service = ItemService(db)
    errors: list[str] = []

    item_ids, next_cursor, has_more = await _resolve_bulk_item_ids(
        item_service, current_user.id, request, "cancel-analysis"
    )

    items_to_process = []
    for item_id in item_ids:
        item = await item_service.get_by_id(item_id, current_user.id)
        if not item:
            errors.append(f"Item {item_id} not found or not owned by user")
            continue
        items_to_process.append(item)

    # Only items still `processing` have anything in flight to abort; anything
    # else (ready, error) is reported as skipped rather than an error.
    processing_items = [
        item
        for item in items_to_process
        if item.status == ItemStatus.processing and not item.is_archived
    ]
    skipped = len(items_to_process) - len(processing_items)

    if not processing_items:
        return BulkCancelAnalysisResponse(
            cancelled=0,
            skipped=skipped,
            errors=errors,
            next_cursor=next_cursor,
            has_more=has_more,
        )

    redis = None
    try:
        redis = await create_pool(get_redis_settings())

        async def abort_job(item: ClothingItem) -> None:
            if not item.ai_job_id:
                return
            try:
                job = Job(item.ai_job_id, redis, _queue_name=queue_for_kind(item.processing_kind))
                await job.abort(timeout=5)
            except Exception as e:
                # The guarded UPDATE below protects against a stray worker
                # finishing after we've flipped status, so a failed/slow abort
                # here must not block the bulk status flip.
                logger.warning(f"Failed to abort AI job for item {item.id}: {e}")

        await asyncio.gather(*(abort_job(item) for item in processing_items))
    except Exception as e:
        logger.error(f"Failed to connect to job queue for bulk cancel-analysis: {e}")
        errors.append("Failed to connect to job queue; item statuses were not changed")
        return BulkCancelAnalysisResponse(
            cancelled=0,
            skipped=skipped,
            errors=errors,
            next_cursor=next_cursor,
            has_more=has_more,
        )
    finally:
        if redis:
            await redis.aclose()

    processing_ids = [item.id for item in processing_items]
    result = await db.execute(
        update(ClothingItem)
        .where(
            ClothingItem.id.in_(processing_ids),
            ClothingItem.status == ItemStatus.processing,
            ClothingItem.is_archived.is_(False),
        )
        .values(
            status=ItemStatus.ready,
            ai_job_id=None,
            ai_started_at=None,
            processing_kind=None,
        )
    )
    await db.commit()

    return BulkCancelAnalysisResponse(
        cancelled=result.rowcount,
        skipped=skipped,
        errors=errors,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@dataclass
class _ImageJobOutcome:
    queued: int = 0
    failed: int = 0
    refused: int = 0
    errors: list[str] = field(default_factory=list)


async def _queue_image_jobs(
    db: AsyncSession,
    item_service: ItemService,
    user_id: UUID,
    item_ids: list[UUID],
    kind: ProcessingKind,
    job_name: str,
    job_args: tuple,
    label: str,
) -> _ImageJobOutcome:
    outcome = _ImageJobOutcome()
    claims: list[tuple[UUID, ImageJobClaim]] = []
    for item_id in item_ids:
        claim = await item_service.claim_for_image_job(item_id, user_id, kind)
        if claim is None:
            outcome.refused += 1
        else:
            claims.append((item_id, claim))
    await db.commit()
    if not claims:
        return outcome

    redis = None
    try:
        redis = await create_pool(get_redis_settings())
    except Exception as e:
        logger.error(f"Failed to connect to Redis for bulk {job_name}: {e}")
        for item_id, claim in claims:
            await item_service.release_image_job_claim(item_id, claim)
        await db.commit()
        raise CodedHTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "JOB_QUEUE_UNAVAILABLE",
            "Failed to connect to job queue",
        ) from None

    try:
        for item_id, claim in claims:
            try:
                job = await redis.enqueue_job(
                    job_name,
                    str(item_id),
                    *job_args,
                    _job_id=claim.job_id,
                    _queue_name=IMAGE_QUEUE,
                    final_status=claim.final_status.value,
                )
                if job is None:
                    raise RuntimeError("enqueue_job returned None")
                outcome.queued += 1
            except Exception as e:
                logger.error(f"Failed to queue {job_name} for {item_id}: {e}")
                outcome.errors.append(f"Failed to queue {label} for item {item_id}")
                await item_service.release_image_job_claim(item_id, claim)
                outcome.failed += 1
        await db.commit()
    finally:
        await redis.aclose()
    return outcome


@router.post("/bulk/rotate", response_model=BulkRotateResponse)
async def bulk_rotate_items(
    request: BulkRotateRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> BulkRotateResponse:
    item_service = ItemService(db)
    failed = 0
    errors: list[str] = []

    item_ids, next_cursor, has_more = await _resolve_bulk_item_ids(
        item_service, current_user.id, request, "rotate"
    )

    items_to_process: list[ClothingItem] = []
    for item_id in item_ids:
        item = await item_service.get_by_id(item_id, current_user.id)
        if not item:
            errors.append(f"Item {item_id} not found or not owned by user")
            failed += 1
            continue
        if not item.image_path:
            errors.append(f"Item {item_id} has no image")
            failed += 1
            continue
        items_to_process.append(item)

    # A concurrent job (tagging, background removal, an earlier rotate) may
    # still be writing image_path/medium_path/thumbnail_path for this item -
    # rotating it now would interleave two _save_all_sizes passes over the same
    # three files, so skip rather than queue.
    already_processing = [item for item in items_to_process if item.status == ItemStatus.processing]
    to_queue = [item for item in items_to_process if item not in already_processing]

    outcome = await _queue_image_jobs(
        db,
        item_service,
        current_user.id,
        [item.id for item in to_queue],
        ProcessingKind.rotate,
        "rotate_item_image_job",
        (request.direction,),
        "rotation",
    )
    errors.extend(outcome.errors)

    return BulkRotateResponse(
        queued=outcome.queued,
        failed=failed + outcome.failed,
        skipped=len(already_processing) + outcome.refused,
        errors=errors,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.post("/export")
async def export_items(
    request: ItemExportRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> Response:
    await rate_limit_by_user(str(current_user.id), "export", max_requests=20, window_seconds=60)
    try:
        exported = await ExportService(db).export(
            current_user,
            request.format,
            item_ids=request.item_ids,
            filters=request.filters,
            excluded_ids=request.excluded_ids,
            include_profile=request.include_profile,
        )
    except ExportTooLargeError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "EXPORT_TOO_LARGE") from e
    return Response(
        content=exported.content,
        media_type=exported.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{exported.filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/bulk/remove-background", response_model=BulkRemoveBackgroundResponse)
async def bulk_remove_background_items(
    request: BulkRemoveBackgroundRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> BulkRemoveBackgroundResponse:
    item_service = ItemService(db)
    failed = 0
    errors: list[str] = []

    item_ids, next_cursor, has_more = await _resolve_bulk_item_ids(
        item_service, current_user.id, request, "remove-background"
    )

    items_to_process: list[ClothingItem] = []
    for item_id in item_ids:
        item = await item_service.get_by_id(item_id, current_user.id)
        if not item:
            errors.append(f"Item {item_id} not found or not owned by user")
            failed += 1
            continue
        if not item.image_path:
            errors.append(f"Item {item_id} has no image")
            failed += 1
            continue
        items_to_process.append(item)

    # Items already processing with a live job are skipped, not re-queued - a
    # second job racing the first would stomp each other's original-backup
    # write. An image job stuck `processing` with no job id (a previously-failed
    # enqueue) gets a fresh job; the claim refuses a stuck tagging row.
    already_processing = [
        item for item in items_to_process if item.status == ItemStatus.processing and item.ai_job_id
    ]
    # original_image_path set means a previous run already flattened this
    # item's background - re-running the provider would stomp the existing
    # backup with a background-removed image of a background-removed image.
    already_done = [
        item
        for item in items_to_process
        if item not in already_processing and item.original_image_path
    ]
    already_done_count = len(already_done)
    to_queue = [
        item
        for item in items_to_process
        if item not in already_processing and item not in already_done
    ]

    outcome = await _queue_image_jobs(
        db,
        item_service,
        current_user.id,
        [item.id for item in to_queue],
        ProcessingKind.background_removal,
        "remove_item_background_job",
        (request.bg_color,),
        "background removal",
    )
    errors.extend(outcome.errors)

    return BulkRemoveBackgroundResponse(
        queued=outcome.queued,
        failed=failed + outcome.failed,
        skipped=len(already_processing) + outcome.refused,
        already_done=already_done_count,
        errors=errors,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/types")
async def get_item_types(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[dict]:
    item_service = ItemService(db)
    return await item_service.get_item_types(current_user.id)


@router.get("/colors")
async def get_color_distribution(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[dict]:
    item_service = ItemService(db)
    return await item_service.get_color_distribution(current_user.id)


def _tagging_scope(user_id: UUID) -> tuple:
    return (
        ClothingItem.user_id == user_id,
        ClothingItem.is_archived.is_(False),
        # Background-removal and rotation jobs reuse status=processing but
        # aren't AI tagging - exclude them so they don't pollute this banner's
        # counts. is_distinct_from (not not_in) so a NULL processing_kind,
        # which every ordinary tagging item has, stays included.
        ClothingItem.processing_kind.is_distinct_from(ProcessingKind.background_removal),
        ClothingItem.processing_kind.is_distinct_from(ProcessingKind.rotate),
    )


async def _analysis_batch_anchor(db: AsyncSession, user_id: UUID) -> datetime | None:
    """Start of the analysis run the user is currently watching, or None when idle.

    A run is identified by time rather than by a tracked batch id, which would
    otherwise have to be threaded from upload through arq and back. Items still
    waiting for their first analysis anchor on the oldest `created_at` among
    them, because a bulk import writes all of its rows within seconds and that
    timestamp then stays put for the whole run, including once only the last
    item is left. Re-analyses of already-tagged items have no such cluster
    (their `created_at` can be months old), so they anchor on when the attempt
    itself started instead; anchoring those on creation would sweep every item
    analyzed since that day into the batch.
    """
    result = await db.execute(
        select(
            func.min(case((ClothingItem.ai_processed.is_(False), ClothingItem.created_at))),
            func.min(func.coalesce(ClothingItem.ai_started_at, ClothingItem.updated_at)),
        ).where(*_tagging_scope(user_id), ClothingItem.status == ItemStatus.processing)
    )
    first_pass_anchor, retry_anchor = result.one()
    return first_pass_anchor or retry_anchor


async def _items_being_analyzed(
    db: AsyncSession, user_id: UUID, limit: int
) -> list[AnalysisInProgress]:
    result = await db.execute(
        select(
            ClothingItem.id,
            ClothingItem.name,
            ClothingItem.type,
            ClothingItem.thumbnail_path,
            ClothingItem.image_path,
            ClothingItem.ai_started_at,
        )
        .where(
            *_tagging_scope(user_id),
            ClothingItem.status == ItemStatus.processing,
            ClothingItem.ai_started_at.is_not(None),
        )
        .order_by(ClothingItem.ai_started_at.asc())
        .limit(limit)
    )
    return [
        AnalysisInProgress(
            item_id=row.id,
            name=row.name,
            type=row.type,
            image_url=sign_optional(row.thumbnail_path, fallback=row.image_path),
            started_at=row.ai_started_at,
        )
        for row in result
    ]


async def _recent_completions(db: AsyncSession, user_id: UUID) -> list[AnalysisCompletion]:
    result = await db.execute(
        select(
            ClothingItem.id,
            ClothingItem.name,
            ClothingItem.type,
            ClothingItem.ai_started_at,
            ClothingItem.ai_completed_at,
        )
        .where(*_tagging_scope(user_id), ClothingItem.ai_completed_at.is_not(None))
        .order_by(ClothingItem.ai_completed_at.desc())
        .limit(RECENT_ANALYSIS_LIMIT)
    )
    completions = []
    for row in result:
        duration = None
        if row.ai_started_at is not None:
            elapsed = (row.ai_completed_at - row.ai_started_at).total_seconds()
            # A clock adjustment between the two writes can invert them; report
            # no duration rather than a negative one.
            duration = round(elapsed, 1) if elapsed >= 0 else None
        completions.append(
            AnalysisCompletion(
                item_id=row.id,
                name=row.name,
                type=row.type,
                duration_seconds=duration,
                completed_at=row.ai_completed_at,
            )
        )
    return completions


async def _recent_failures(db: AsyncSession, user_id: UUID) -> list[AnalysisFailure]:
    result = await db.execute(
        select(
            ClothingItem.id,
            ClothingItem.name,
            ClothingItem.type,
            ClothingItem.ai_failed_at,
            ClothingItem.ai_raw_response,
        )
        .where(*_tagging_scope(user_id), ClothingItem.status == ItemStatus.error)
        .order_by(ClothingItem.ai_failed_at.desc().nullslast())
        .limit(RECENT_ANALYSIS_LIMIT)
    )
    failures = []
    for row in result:
        reason = failure_reason(row.ai_raw_response)
        failures.append(
            AnalysisFailure(
                item_id=row.id,
                name=row.name,
                type=row.type,
                error=reason.error,
                error_code=reason.code,
                error_params=reason.params,
                failed_at=row.ai_failed_at,
            )
        )
    return failures


@router.get("/tagging-progress", response_model=TaggingProgressResponse)
async def get_tagging_progress(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> TaggingProgressResponse:
    # Wardrobe-wide, not page-scoped: the client can only see the page it asked
    # for, so a 100-image upload showed at most "20 analyzing". Grouped in one
    # query on both status and whether the job has actually started, so the
    # queued/analyzing split can never drift against `processing` the way two
    # separate queries could under concurrent worker commits.
    result = await db.execute(
        select(ClothingItem.status, ClothingItem.ai_started_at.is_(None), func.count())
        .where(*_tagging_scope(current_user.id))
        .group_by(ClothingItem.status, ClothingItem.ai_started_at.is_(None))
    )
    queued = 0
    analyzing = 0
    failed = 0
    total = 0
    for status_value, is_null, n in result:
        status_str = str(getattr(status_value, "value", status_value))
        total += n
        if status_str == ItemStatus.processing.value:
            if is_null:
                queued += n
            else:
                analyzing += n
        elif status_str == ItemStatus.error.value:
            failed += n
    processing = queued + analyzing

    concurrency = get_settings().ai_tagging_concurrency
    anchor = await _analysis_batch_anchor(db, current_user.id)
    batch_completed = 0
    batch_failed = 0
    if anchor is not None:
        batch_row = await db.execute(
            select(
                func.count().filter(ClothingItem.ai_completed_at >= anchor),
                func.count().filter(
                    ClothingItem.status == ItemStatus.error,
                    ClothingItem.ai_failed_at >= anchor,
                ),
            ).where(*_tagging_scope(current_user.id))
        )
        batch_completed, batch_failed = batch_row.one()

    current = await _items_being_analyzed(db, current_user.id, concurrency)
    recent = await _recent_completions(db, current_user.id)
    failures = await _recent_failures(db, current_user.id)

    durations = [c.duration_seconds for c in recent if c.duration_seconds is not None]
    avg_duration = sum(durations) / len(durations) if durations else None
    eta = round(processing * avg_duration / max(concurrency, 1), 1) if avg_duration else None

    return TaggingProgressResponse(
        processing=processing,
        queued=queued,
        analyzing=analyzing,
        failed=failed,
        completed=total - processing - failed,
        total=total,
        batch_total=batch_completed + batch_failed + processing,
        batch_completed=batch_completed,
        batch_failed=batch_failed,
        current=current,
        recent=recent,
        failures=failures,
        avg_duration_seconds=round(avg_duration, 1) if avg_duration is not None else None,
        eta_seconds=eta,
        concurrency=concurrency,
    )


@router.get("/{item_id}", response_model=ItemResponse)
async def get_item(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    return ItemResponse.model_validate(item)


@router.patch("/{item_id}", response_model=ItemResponse)
async def update_item(
    item_id: UUID,
    item_data: ItemUpdate,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    update_data = item_data.model_dump(exclude_unset=True)
    if any(_has_tag_content(f, update_data.get(f)) for f in TAG_WRITEBACK_FIELDS):
        item.tagging_status = TaggingStatus.tagged
        item.tagged_by = TaggedBy.manual
        item.tagged_at = datetime.now(UTC)

    try:
        item = await item_service.update(item, item_data)
    except TagVocabularyError as e:
        raise http_error(status.HTTP_422_UNPROCESSABLE_ENTITY, e, "INVALID_TAG_VALUE") from e
    return ItemResponse.model_validate(item)


@router.delete("/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_item(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    _delete_item_files(ImageService(), item)
    await item_service.delete(item)


@router.post("/{item_id}/archive", response_model=ItemResponse)
async def archive_item(
    item_id: UUID,
    request: ArchiveRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    item = await item_service.archive(item, request.reason)
    return ItemResponse.model_validate(item)


@router.post("/{item_id}/restore", response_model=ItemResponse)
async def restore_item(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    item = await item_service.restore(item)
    return ItemResponse.model_validate(item)


@router.post("/{item_id}/wear", response_model=ItemResponse)
async def log_item_wear(
    item_id: UUID,
    request: LogWearRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    try:
        worn_at = resolve_worn_date(current_user, request.worn_at)
    except WornDateInFutureError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "WORN_DATE_IN_FUTURE") from None

    await item_service.log_wear(
        item=item,
        worn_at=worn_at,
        occasion=request.occasion,
        notes=request.notes,
    )

    worn = await item_service.get_by_id(item_id, current_user.id)
    return ItemResponse.model_validate(worn)


@router.get("/{item_id}/history")
async def get_item_history(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    limit: int = Query(10, ge=1, le=100),
) -> list[dict]:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    # Eagerly load outfit and its items for context
    result = await db.execute(
        select(ItemHistory)
        .where(ItemHistory.item_id == item_id)
        .options(
            selectinload(ItemHistory.outfit)
            .selectinload(Outfit.items)
            .selectinload(OutfitItem.item)
        )
        .order_by(ItemHistory.worn_at.desc())
        .limit(limit)
    )
    history = list(result.scalars().all())

    entries = []
    for h in history:
        entry = {
            "id": str(h.id),
            "worn_at": h.worn_at.isoformat(),
            "occasion": h.occasion,
            "notes": h.notes,
        }
        if h.outfit:
            entry["outfit"] = {
                "id": str(h.outfit.id),
                "occasion": h.outfit.occasion,
                "items": [
                    {
                        "id": str(oi.item.id),
                        "type": oi.item.type,
                        "name": oi.item.name,
                        "thumbnail_url": sign_optional(oi.item.thumbnail_path),
                    }
                    for oi in sorted(h.outfit.items, key=lambda x: x.position)
                ],
            }
        entries.append(entry)

    return entries


@router.get("/{item_id}/wear-stats")
async def get_item_wear_stats(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    return await item_service.get_wear_stats(item, get_user_today(current_user))


@router.post("/{item_id}/wash", response_model=ItemResponse)
async def log_item_wash(
    item_id: UUID,
    request: LogWashRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    if item.wears_since_wash == 0:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "ITEM_ALREADY_CLEAN",
            "Item is already clean (0 wears since last wash)",
        )

    try:
        washed_at = resolve_wash_date(current_user, request.washed_at)
    except WashDateInFutureError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "WASH_DATE_IN_FUTURE") from None

    await item_service.log_wash(
        item=item,
        washed_at=washed_at,
        method=request.method,
        notes=request.notes,
    )

    washed = await item_service.get_by_id(item_id, current_user.id)
    return ItemResponse.model_validate(washed)


@router.get("/{item_id}/wash-history", response_model=list[WashHistoryResponse])
async def get_item_wash_history(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    limit: int = Query(10, ge=1, le=100),
) -> list[WashHistoryResponse]:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    history = await item_service.get_wash_history(item_id, limit)
    return [WashHistoryResponse.model_validate(h) for h in history]


@router.post("/{item_id}/analyze", response_model=dict)
async def trigger_ai_analysis(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    replace: bool = Query(
        False,
        description="Overwrite the AI's earlier tags, keeping any a person edited by hand, "
        "instead of only filling the empty ones.",
    ),
) -> dict:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")
    _refuse_archived(item)

    if not settings.effective_ai_vision_enabled:
        await item_service.mark_pending(item, set_ready=True)
        await db.commit()
        return {"status": "deferred", "reason": "vision disabled"}

    image_service = ImageService()
    # Only sent when replacing, so a plain re-analysis enqueues exactly what it always did.
    job_options = {"replace": True} if replace else {}

    if item.status == ItemStatus.processing and item.ai_job_id:
        # Dedup: a live job already owns this item. If ai_job_id is None instead,
        # a prior enqueue silently failed and there's nothing to dedup against -
        # fall through to a fresh enqueue below.
        return {"status": "already_queued", "job_id": item.ai_job_id}

    if item.status == ItemStatus.error:
        # Cooldown gate: internal retry (ai_service.py's fallback loop, arq's own
        # backoff) already exhausted itself before this item reached `error`, so
        # an instant manual retry only "works" by luck. Gated separately from the
        # branch above - every other status keeps the unconditional enqueue below
        # untouched.
        image_path = item.image_path
        job_id, retry_after_seconds = await item_service.claim_error_item_for_retry(
            item.id, settings.ai_retry_cooldown_seconds
        )
        if job_id is None:
            if retry_after_seconds is not None:
                return {"status": "cooldown", "retry_after_seconds": retry_after_seconds}
            # Lost a concurrent claim on this same item - report its real
            # current state instead of a stale in-memory guess.
            current = await item_service.get_by_id(item_id, current_user.id)
            return {
                "status": "already_queued",
                "job_id": current.ai_job_id if current else None,
            }

        await db.commit()
        try:
            redis = await create_pool(get_redis_settings())
            try:
                full_image_path = str(image_service.get_image_path(image_path))
                enqueued = await redis.enqueue_job(
                    "tag_item_image",
                    str(item_id),
                    full_image_path,
                    _job_id=job_id,
                    _queue_name=TAGGING_QUEUE,
                    **job_options,
                )
                if enqueued is None:
                    raise RuntimeError("enqueue_job returned None")
                logger.info(f"Queued AI re-analysis job for item {item_id}")
                return {"status": "queued", "job_id": job_id}
            finally:
                await redis.aclose()
        except Exception as e:
            logger.error(f"Failed to queue AI analysis job: {e}")
            await item_service.release_failed_claim(item_id, job_id)
            await db.commit()
            raise CodedHTTPException(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                "ANALYSIS_QUEUE_FAILED",
                "Failed to queue AI analysis",
            ) from None

    try:
        item.status = ItemStatus.processing
        item.ai_started_at = None
        item.processing_kind = None
        await db.commit()

        redis = await create_pool(get_redis_settings())
        try:
            full_image_path = str(image_service.get_image_path(item.image_path))
            job = await redis.enqueue_job(
                "tag_item_image",
                str(item.id),
                full_image_path,
                _queue_name=TAGGING_QUEUE,
                **job_options,
            )
            item.ai_job_id = job.job_id
            await db.commit()
            logger.info(f"Queued AI re-analysis job for item {item.id}")
            return {"status": "queued", "job_id": job.job_id}
        finally:
            await redis.aclose()
    except Exception as e:
        logger.error(f"Failed to queue AI analysis job: {e}")
        raise CodedHTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "ANALYSIS_QUEUE_FAILED",
            "Failed to queue AI analysis",
        ) from None


@router.post("/{item_id}/retag", response_model=ItemResponse)
async def retag_item(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")
    _refuse_archived(item)

    item = await item_service.mark_pending(item)
    return ItemResponse.model_validate(item)


@router.post("/{item_id}/cancel-analysis", response_model=ItemResponse)
async def cancel_item_analysis(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")
    _refuse_archived(item)

    if item.status != ItemStatus.processing:
        return ItemResponse.model_validate(item)

    if item.ai_job_id:
        redis = None
        try:
            redis = await create_pool(get_redis_settings())
            job = Job(item.ai_job_id, redis, _queue_name=queue_for_kind(item.processing_kind))
            await job.abort(timeout=5)
        except Exception as e:
            # abort failing or timing out must not block the status flip below;
            # the guarded UPDATE in update_item_status_to_error protects against
            # a stray worker finishing this job after we've already flipped it.
            logger.warning(f"Failed to abort AI job for item {item_id}: {e}")
        finally:
            if redis:
                await redis.aclose()

    await db.execute(
        update(ClothingItem)
        .where(
            ClothingItem.id == item.id,
            ClothingItem.status == ItemStatus.processing,
            ClothingItem.is_archived.is_(False),
        )
        .values(status=ItemStatus.ready, ai_job_id=None, ai_started_at=None, processing_kind=None)
    )
    await db.commit()
    # updated_at is recomputed by a DB-side trigger on UPDATE, so the Core update()
    # above leaves the in-memory value stale; refresh it explicitly alongside the
    # columns we changed instead of a bare refresh(), which would also expire the
    # already eager-loaded additional_images relationship and blow up serialization.
    await db.refresh(
        item,
        attribute_names=["status", "ai_job_id", "ai_started_at", "processing_kind", "updated_at"],
    )
    return ItemResponse.model_validate(item)


async def _rewrite_item_image(
    db: AsyncSession,
    item: ClothingItem,
    rewrite: Callable[[dict[str, str | None]], dict[str, str | None]],
) -> None:
    """Swap the item's photo for files `rewrite` writes under new names, under the row lock.

    `rewrite` runs in a thread because decoding and encoding a large photo would
    stall the event loop for seconds. The files it replaced are deleted only
    once the new names are committed.
    """
    current = await ItemService(db).lock_image_paths(item.id)
    if current is None:
        raise CodedHTTPException(
            status.HTTP_409_CONFLICT, "ITEM_BUSY", "Item has a background job in progress"
        )
    written = await asyncio.to_thread(rewrite, current)
    await db.execute(update(ClothingItem).where(ClothingItem.id == item.id).values(**written))
    await db.commit()
    ImageService().delete_superseded(current, written)
    await db.refresh(item, attribute_names=[*written, "updated_at"])


@router.post("/{item_id}/rotate", response_model=ItemResponse)
async def rotate_item_image(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    direction: str = Query(
        "cw",
        regex="^(cw|ccw)$",
        description="Rotation direction: cw (clockwise) or ccw (counter-clockwise)",
    ),
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")
    _refuse_archived(item)

    if not item.image_path:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST, "ITEM_HAS_NO_IMAGE", "Item has no image"
        )

    try:
        await _rewrite_item_image(
            db, item, lambda paths: ImageService().rotate_image(paths["image_path"], direction)
        )
        return ItemResponse.model_validate(item)
    except CodedHTTPException:
        raise
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "IMAGE_ROTATE_FAILED") from None
    except Exception as e:
        logger.error(f"Failed to rotate image: {e}")
        raise CodedHTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, "IMAGE_ROTATE_FAILED", "Failed to rotate image"
        ) from None


@router.post("/{item_id}/remove-background", response_model=RemoveBackgroundQueuedResponse)
async def remove_item_background(
    item_id: UUID,
    request: RemoveBackgroundRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> RemoveBackgroundQueuedResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    if not item.image_path:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST, "ITEM_HAS_NO_IMAGE", "Item has no image"
        )

    _refuse_archived(item)

    claim = await item_service.claim_for_image_job(
        item.id, current_user.id, ProcessingKind.background_removal
    )
    if claim is None:
        raise CodedHTTPException(
            status.HTTP_409_CONFLICT, "ITEM_BUSY", "Item has a background job in progress"
        )
    await db.commit()

    redis = None
    try:
        redis = await create_pool(get_redis_settings())
        job = await redis.enqueue_job(
            "remove_item_background_job",
            str(item.id),
            request.bg_color,
            _job_id=claim.job_id,
            _queue_name=IMAGE_QUEUE,
            final_status=claim.final_status.value,
        )
        if job is None:
            raise RuntimeError("enqueue_job returned None")
    except Exception as e:
        logger.error(f"Failed to queue background removal for {item.id}: {e}")
        await item_service.release_image_job_claim(item.id, claim)
        await db.commit()
        raise CodedHTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "JOB_QUEUE_UNAVAILABLE",
            "Failed to queue background removal",
        ) from None
    finally:
        if redis:
            await redis.aclose()

    return RemoveBackgroundQueuedResponse(job_id=claim.job_id)


@router.post("/{item_id}/restore-original", response_model=ItemResponse)
async def restore_item_original(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")
    _refuse_archived(item)

    def restore(paths: dict[str, str | None]) -> dict[str, str | None]:
        if not paths["original_image_path"]:
            raise CodedValueError("No original image to restore", code="NO_ORIGINAL_IMAGE")
        restored = ImageService().restore_original(paths["original_image_path"])
        return {**restored, "original_image_path": None}

    try:
        await _rewrite_item_image(db, item, restore)
    except CodedHTTPException:
        raise
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "IMAGE_RESTORE_FAILED") from None
    except Exception as e:
        logger.error(f"Failed to restore original image: {e}")
        raise CodedHTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "IMAGE_RESTORE_FAILED",
            "Failed to restore original image",
        ) from None

    return ItemResponse.model_validate(item)


@router.put("/{item_id}/image", response_model=ItemResponse)
async def replace_item_image(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    image: UploadFile = File(...),
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    image_service = ImageService()
    content = await _read_image_or_413(image)
    content_type = image.content_type or "application/octet-stream"

    if not image_service.validate_image(content, content_type):
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "INVALID_IMAGE",
            "Invalid image file. Supported formats: JPEG, PNG, WebP, HEIC",
        )

    old_paths = await item_service.lock_image_paths(item.id)
    if old_paths is None:
        raise CodedHTTPException(
            status.HTTP_409_CONFLICT, "ITEM_BUSY", "Item has a background job in progress"
        )

    try:
        image_paths = await image_service.process_and_store(
            user_id=current_user.id,
            image_data=content,
            original_filename=image.filename or "upload.jpg",
        )
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INVALID_IMAGE") from None

    item.image_path = image_paths["image_path"]
    item.medium_path = image_paths["medium_path"]
    item.thumbnail_path = image_paths["thumbnail_path"]
    item.image_hash = image_paths["image_hash"]
    item.original_image_path = None
    await db.commit()
    await db.refresh(
        item,
        attribute_names=[
            "image_path",
            "medium_path",
            "thumbnail_path",
            "image_hash",
            "original_image_path",
            "updated_at",
        ],
    )

    # Old files are removed only after the new paths are committed, so a failed
    # commit cannot leave the item pointing at deleted files
    image_service.delete_images(old_paths)

    return ItemResponse.model_validate(item)


@router.post(
    "/{item_id}/images", response_model=ItemImageResponse, status_code=status.HTTP_201_CREATED
)
async def add_item_image(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    image: UploadFile = File(...),
) -> ItemImageResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    # Check max images limit
    count_result = await db.execute(select(func.count()).where(ItemImage.item_id == item_id))
    current_count = count_result.scalar() or 0
    if current_count >= MAX_ADDITIONAL_IMAGES:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "MAX_ADDITIONAL_IMAGES",
            f"Maximum of {MAX_ADDITIONAL_IMAGES} additional images per item",
            {"limit": MAX_ADDITIONAL_IMAGES},
        )

    # Process image
    image_service_inst = ImageService()
    content = await _read_image_or_413(image)
    content_type = image.content_type or "application/octet-stream"

    if not image_service_inst.validate_image(content, content_type):
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "INVALID_IMAGE",
            "Invalid image file. Supported formats: JPEG, PNG, WebP, HEIC",
        )

    try:
        image_paths = await image_service_inst.process_and_store(
            user_id=current_user.id,
            image_data=content,
            original_filename=image.filename or "upload.jpg",
        )
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INVALID_IMAGE") from None

    item_image = ItemImage(
        item_id=item_id,
        image_path=image_paths["image_path"],
        thumbnail_path=image_paths.get("thumbnail_path"),
        medium_path=image_paths.get("medium_path"),
        position=current_count,
    )
    db.add(item_image)
    await db.flush()
    await db.refresh(item_image)

    return ItemImageResponse.model_validate(item_image)


@router.delete("/{item_id}/images/{image_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_item_image(
    item_id: UUID,
    image_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    result = await db.execute(
        select(ItemImage).where(ItemImage.id == image_id, ItemImage.item_id == item_id)
    )
    item_image = result.scalar_one_or_none()

    if not item_image:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "IMAGE_NOT_FOUND", "Image not found")

    # Delete image files
    image_service_inst = ImageService()
    image_service_inst.delete_images(
        {
            "image_path": item_image.image_path,
            "medium_path": item_image.medium_path,
            "thumbnail_path": item_image.thumbnail_path,
        }
    )

    await db.delete(item_image)
    await db.flush()


@router.patch("/{item_id}/images/reorder", response_model=list[ItemImageResponse])
async def reorder_item_images(
    item_id: UUID,
    request: ReorderImagesRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[ItemImageResponse]:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    result = await db.execute(select(ItemImage).where(ItemImage.item_id == item_id))
    images = {img.id: img for img in result.scalars().all()}

    for position, img_id in enumerate(request.image_ids):
        if img_id in images:
            images[img_id].position = position

    await db.flush()

    # Return in new order
    ordered = sorted(images.values(), key=lambda x: x.position)
    return [ItemImageResponse.model_validate(img) for img in ordered]


@router.post("/{item_id}/images/{image_id}/set-primary", response_model=ItemResponse)
async def set_primary_image(
    item_id: UUID,
    image_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    item_service = ItemService(db)
    item = await item_service.get_by_id(item_id, current_user.id)

    if not item:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")

    result = await db.execute(
        select(ItemImage).where(ItemImage.id == image_id, ItemImage.item_id == item_id)
    )
    item_image = result.scalar_one_or_none()

    if not item_image:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "IMAGE_NOT_FOUND", "Image not found")

    # Swap paths: current primary -> additional, additional -> primary
    old_primary = {
        "image_path": item.image_path,
        "thumbnail_path": item.thumbnail_path,
        "medium_path": item.medium_path,
    }

    item.image_path = item_image.image_path
    item.thumbnail_path = item_image.thumbnail_path
    item.medium_path = item_image.medium_path

    item_image.image_path = old_primary["image_path"]
    item_image.thumbnail_path = old_primary["thumbnail_path"]
    item_image.medium_path = old_primary["medium_path"]

    await db.flush()
    await db.refresh(item)
    return ItemResponse.model_validate(item)
