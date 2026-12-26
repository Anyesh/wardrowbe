import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select

from app.config import get_settings
from app.database import DbSession
from app.models.preference import UserPreference
from app.models.user import User
from app.services.ai_service import (
    AIDisabledError,
    AIService,
    AIUnusableResponseError,
    require_internal_ai,
)
from app.services.image_service import ImageService
from app.services.photo_grouping import MAX_GROUPING_PHOTOS
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException
from app.utils.rate_limit import rate_limit_by_user
from app.utils.uploads import read_upload_within_limit

logger = logging.getLogger(__name__)
settings = get_settings()

router = APIRouter(prefix="/items", tags=["Items"])


class SuggestGroupsResponse(BaseModel):
    # Positions of the uploaded files, one list per garment with its main photo first.
    groups: list[list[int]]


async def _readable_photo(image_service: ImageService, upload: UploadFile) -> bytes | None:
    """A small copy of the photo, or None for a file the wardrobe could not store either."""
    try:
        content = await read_upload_within_limit(upload, settings.max_upload_size_mb)
        if not image_service.validate_image(content, upload.content_type or ""):
            return None
        return await asyncio.to_thread(
            image_service.small_copy, content, upload.filename or "upload.jpg"
        )
    except Exception as e:
        # Decoders raise more than ValueError on a damaged file (SyntaxError for a PNG), and one
        # bad photo must not cost the suggestion for the others.
        logger.warning(f"Leaving an unreadable photo out of the grouping: {e}")
        return None


@router.post("/suggest-groups", response_model=SuggestGroupsResponse)
async def suggest_photo_groups(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    images: list[UploadFile] = File(..., description="Photos about to be uploaded"),
) -> SuggestGroupsResponse:
    """Suggest which photos show the same garment. Writes nothing."""
    try:
        require_internal_ai("vision")
    except AIDisabledError as e:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "AI_VISION_DISABLED", "AI vision is disabled"
        ) from e
    if len(images) > MAX_GROUPING_PHOTOS:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "BULK_LIMIT_EXCEEDED",
            f"Maximum {MAX_GROUPING_PHOTOS} photos can be grouped at a time",
            {"limit": MAX_GROUPING_PHOTOS},
        )
    await rate_limit_by_user(current_user.id, "suggest-groups", max_requests=10, window_seconds=60)

    image_service = ImageService()
    # One at a time, so a batch of large photos is never held in memory together.
    photos = [await _readable_photo(image_service, image) for image in images]

    ai_endpoints = (
        await db.execute(
            select(UserPreference.ai_endpoints).where(UserPreference.user_id == current_user.id)
        )
    ).scalar_one_or_none()
    # Gives the connection back to the pool: the model can take minutes to answer.
    await db.commit()
    try:
        groups = await AIService(endpoints=ai_endpoints).group_photos(photos)
    except AIUnusableResponseError as e:
        logger.error(f"Photo grouping answer could not be used: {e}")
        raise CodedHTTPException(
            status.HTTP_502_BAD_GATEWAY, "AI_RESPONSE_UNUSABLE", "The AI answer could not be read"
        ) from e
    except Exception as e:
        logger.error(f"Photo grouping failed: {e}")
        raise CodedHTTPException(
            status.HTTP_502_BAD_GATEWAY, "AI_UNREACHABLE", "The AI service could not be reached"
        ) from e
    return SuggestGroupsResponse(groups=groups)
