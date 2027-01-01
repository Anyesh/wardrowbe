import asyncio
from dataclasses import asdict
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy import func, select

from app.api.items import MAX_ADDITIONAL_IMAGES, mark_tagged_by_hand
from app.database import DbSession
from app.models.item import ClothingItem, ItemImage
from app.models.user import User
from app.schemas.item import ItemResponse
from app.schemas.item_lookup import (
    LookupApplyRequest,
    LookupCandidate,
    LookupDetails,
    LookupDetailsRequest,
    LookupRequest,
    LookupResponse,
)
from app.services.image_service import IMAGE_MIME_TYPES, ImageService
from app.services.item_lookup_service import (
    MAX_IMAGE_BYTES,
    USER_AGENT,
    LookupFailedError,
    LookupProvider,
    default_query,
    fetch_details,
    find_candidates,
    get_lookup_provider,
)
from app.services.item_service import ItemService, TagVocabularyError
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException, http_error
from app.utils.rate_limit import rate_limit_by_user
from app.utils.safe_fetch import FetchError, safe_fetch

router = APIRouter(prefix="/items", tags=["Items"])

_EXTENSION_OF = {mime: extension for extension, mime in IMAGE_MIME_TYPES.items()}


def require_lookup_provider() -> LookupProvider:
    provider = get_lookup_provider()
    if provider is None:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "ITEM_LOOKUP_DISABLED",
            "Item lookup is not set up on this server",
        )
    return provider


Provider = Annotated[LookupProvider, Depends(require_lookup_provider)]


async def _owned_item(db: DbSession, item_id: UUID, user: User) -> ClothingItem:
    item = await ItemService(db).get_by_id(item_id, user.id)
    if item is None:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "ITEM_NOT_FOUND", "Item not found")
    return item


@router.post("/{item_id}/lookup", response_model=LookupResponse)
async def look_up_item(
    item_id: UUID,
    request: LookupRequest,
    provider: Provider,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> LookupResponse:
    """Search online for products like this item. Writes nothing."""
    item = await _owned_item(db, item_id, current_user)
    query = " ".join((request.query or "").split()) or default_query(item)
    if not query:
        return LookupResponse(query="", candidates=[])
    await rate_limit_by_user(current_user.id, "item-lookup", max_requests=20, window_seconds=60)
    try:
        candidates = await find_candidates(provider, query)
    except LookupFailedError as e:
        raise http_error(status.HTTP_502_BAD_GATEWAY, e, "ITEM_LOOKUP_FAILED") from None
    return LookupResponse(
        query=query,
        candidates=[LookupCandidate(**asdict(c), site=c.site) for c in candidates],
    )


@router.post("/{item_id}/lookup/details", response_model=LookupDetails)
async def read_lookup_details(
    item_id: UUID,
    request: LookupDetailsRequest,
    provider: Provider,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> LookupDetails:
    """Read the details on the page of the picked product. Writes nothing."""
    await _owned_item(db, item_id, current_user)
    await rate_limit_by_user(current_user.id, "item-lookup", max_requests=20, window_seconds=60)
    details = await fetch_details(request.url)
    if details is None:
        return LookupDetails(page_read=False)
    return LookupDetails(page_read=True, **asdict(details))


@router.post("/{item_id}/lookup/apply", response_model=ItemResponse)
async def apply_lookup(
    item_id: UUID,
    request: LookupApplyRequest,
    provider: Provider,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> ItemResponse:
    """Save the reviewed fields and, if one was picked, the product photo.

    The product photo becomes the main one, and the photo the item had is kept beside it.
    """
    item = await _owned_item(db, item_id, current_user)
    await rate_limit_by_user(current_user.id, "item-lookup", max_requests=20, window_seconds=60)
    item_service = ItemService(db)

    new_paths: dict[str, str] | None = None
    if request.image_url:
        new_paths = await _use_product_photo(db, item, request.image_url, current_user)
    mark_tagged_by_hand(item, request.item)
    try:
        item = await item_service.update(item, request.item)
        await db.commit()
    except Exception as e:
        if new_paths:
            await asyncio.to_thread(ImageService().delete_images, new_paths)
        if isinstance(e, TagVocabularyError):
            raise http_error(status.HTTP_422_UNPROCESSABLE_ENTITY, e, "INVALID_TAG_VALUE") from e
        raise
    item = await _owned_item(db, item_id, current_user)
    return ItemResponse.model_validate(item)


async def _use_product_photo(
    db: DbSession, item: ClothingItem, image_url: str, user: User
) -> dict[str, str]:
    count = await db.scalar(select(func.count()).where(ItemImage.item_id == item.id)) or 0
    if count >= MAX_ADDITIONAL_IMAGES:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "MAX_ADDITIONAL_IMAGES",
            f"Maximum of {MAX_ADDITIONAL_IMAGES} additional images per item",
            {"limit": MAX_ADDITIONAL_IMAGES},
        )

    try:
        fetched = await safe_fetch(
            image_url,
            max_bytes=MAX_IMAGE_BYTES,
            headers={"User-Agent": USER_AGENT, "Accept": ", ".join(_EXTENSION_OF)},
        )
    except FetchError as e:
        raise http_error(status.HTTP_502_BAD_GATEWAY, e, "FETCH_FAILED") from None

    images = ImageService()
    invalid = CodedHTTPException(
        status.HTTP_400_BAD_REQUEST,
        "INVALID_IMAGE",
        "Invalid image file. Supported formats: JPEG, PNG, WebP, HEIC",
    )
    # Not a registered type, but many shops send it.
    mime_type = "image/jpeg" if fetched.content_type == "image/jpg" else fetched.content_type
    if not images.validate_image(fetched.content, mime_type):
        raise invalid

    # Locked only now, so a slow shop does not hold the row.
    old_paths = await ItemService(db).lock_image_paths(item.id)
    if old_paths is None:
        raise CodedHTTPException(
            status.HTTP_409_CONFLICT, "ITEM_BUSY", "Item has a background job in progress"
        )
    try:
        paths = await images.process_and_store(
            user_id=user.id,
            image_data=fetched.content,
            original_filename="product" + _EXTENSION_OF[mime_type],
        )
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INVALID_IMAGE") from None

    # The item's hash stays that of the person's own photo, which is the one that could be
    # uploaded a second time.
    paths.pop("image_hash")
    position = await db.scalar(
        select(func.coalesce(func.max(ItemImage.position), -1) + 1).where(
            ItemImage.item_id == item.id
        )
    )
    db.add(
        ItemImage(
            item_id=item.id, position=position, **{column: old_paths[column] for column in paths}
        )
    )
    for column, path in paths.items():
        setattr(item, column, path)
    await db.flush()
    db.expire(item, ["additional_images"])
    return paths
