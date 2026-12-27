import asyncio
import logging
from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pydantic import BaseModel, ConfigDict, Field, computed_field
from sqlalchemy import and_, select

from app.api.pagination import PaginationParams
from app.database import DbSession
from app.models.outfit import PAIRING_SOURCE_CLAUSE, Outfit
from app.models.user import User
from app.schemas.outfit import MAX_AUTHORING_TEXT_LENGTH, OutfitAttributeFields
from app.services.ai_service import AIDisabledError
from app.services.external_outfit_service import ExternalOutfitService
from app.services.outfit_photos import all_photo_paths, delete_photo_files
from app.services.pairing_service import (
    AIGenerationError,
    InsufficientItemsError,
    PairingService,
)
from app.services.studio_service import ItemOwnershipError
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException, http_error
from app.utils.rate_limit import rate_limit_by_user
from app.utils.signed_urls import sign_image_url, sign_optional

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/pairings", tags=["Pairings"])


# Request/Response schemas
class GeneratePairingsRequest(BaseModel):
    num_pairings: int = Field(default=3, ge=1, le=5, description="Number of pairings to generate")


class SourceItemResponse(BaseModel):
    id: UUID
    type: str
    subtype: str | None = None
    name: str | None = None
    primary_color: str | None = None
    image_path: str
    thumbnail_path: str | None = None

    @computed_field
    @property
    def image_url(self) -> str:
        return sign_image_url(self.image_path)

    @computed_field
    @property
    def thumbnail_url(self) -> str | None:
        return sign_optional(self.thumbnail_path)


class PairingItemResponse(BaseModel):
    id: UUID
    type: str
    subtype: str | None = None
    name: str | None = None
    primary_color: str | None = None
    colors: list[str] = []
    image_path: str
    thumbnail_path: str | None = None
    layer_type: str | None = None
    position: int

    @computed_field
    @property
    def image_url(self) -> str:
        return sign_image_url(self.image_path)

    @computed_field
    @property
    def thumbnail_url(self) -> str | None:
        return sign_optional(self.thumbnail_path)


class FeedbackSummary(BaseModel):
    rating: int | None = None
    comment: str | None = None
    worn_at: date | None = None


class FamilyRatingResponse(BaseModel):
    id: UUID
    user_id: UUID
    user_display_name: str
    user_avatar_url: str | None = None
    rating: int
    comment: str | None = None
    created_at: datetime


class PairingResponse(BaseModel):
    id: UUID
    occasion: str
    scheduled_for: date
    status: str
    source: str
    reasoning: str | None = None
    style_notes: str | None = None
    seasons: list[str] = Field(default_factory=list)
    season: str | None = Field(None, description="Deprecated: the first of seasons")
    formality: str | None = None
    palette: list[str] | None = None
    notes: str | None = None
    highlights: list[str] | None = None
    source_item: SourceItemResponse | None = None
    items: list[PairingItemResponse]
    feedback: FeedbackSummary | None = None
    family_ratings: list[FamilyRatingResponse] | None = None
    family_rating_average: float | None = None
    family_rating_count: int | None = None
    created_at: datetime


class PairingListResponse(BaseModel):
    pairings: list[PairingResponse]
    total: int
    page: int
    page_size: int
    has_more: bool


class GeneratePairingsResponse(BaseModel):
    generated: int
    pairings: list[PairingResponse]


def pairing_to_response(outfit: Outfit) -> PairingResponse:
    items = []
    for outfit_item in sorted(outfit.items, key=lambda x: x.position):
        item = outfit_item.item
        items.append(
            PairingItemResponse(
                id=item.id,
                type=item.type,
                subtype=item.subtype,
                name=item.name,
                primary_color=item.primary_color,
                colors=item.colors or [],
                image_path=item.image_path,
                thumbnail_path=item.thumbnail_path,
                layer_type=outfit_item.layer_type,
                position=outfit_item.position,
            )
        )

    # Build source item response
    source_item_response = None
    if outfit.source_item:
        source_item_response = SourceItemResponse(
            id=outfit.source_item.id,
            type=outfit.source_item.type,
            subtype=outfit.source_item.subtype,
            name=outfit.source_item.name,
            primary_color=outfit.source_item.primary_color,
            image_path=outfit.source_item.image_path,
            thumbnail_path=outfit.source_item.thumbnail_path,
        )

    # Build feedback summary
    feedback_summary = None
    if outfit.feedback:
        feedback_summary = FeedbackSummary(
            rating=outfit.feedback.rating,
            comment=outfit.feedback.comment,
            worn_at=outfit.feedback.worn_at,
        )

    # Extract highlights from ai_raw_response
    highlights = None
    if outfit.ai_raw_response and isinstance(outfit.ai_raw_response, dict):
        raw_highlights = outfit.ai_raw_response.get("highlights")
        if raw_highlights and isinstance(raw_highlights, list):
            highlights = raw_highlights

    family_ratings_list = None
    family_rating_average = None
    family_rating_count = None
    if hasattr(outfit, "family_ratings") and outfit.family_ratings:
        family_ratings_list = [
            FamilyRatingResponse(
                id=r.id,
                user_id=r.user_id,
                user_display_name=r.user.display_name or r.user.email if r.user else "Unknown",
                user_avatar_url=r.user.avatar_url if r.user else None,
                rating=r.rating,
                comment=r.comment,
                created_at=r.created_at,
            )
            for r in outfit.family_ratings
        ]
        family_rating_count = len(outfit.family_ratings)
        if family_rating_count > 0:
            family_rating_average = (
                sum(r.rating for r in outfit.family_ratings) / family_rating_count
            )

    return PairingResponse(
        id=outfit.id,
        occasion=outfit.occasion,
        scheduled_for=outfit.scheduled_for,
        status=outfit.status.value,
        source=outfit.source.value,
        reasoning=outfit.reasoning,
        style_notes=outfit.style_notes,
        seasons=outfit.seasons,
        season=outfit.season,
        formality=outfit.formality,
        palette=outfit.palette,
        notes=outfit.notes,
        highlights=highlights,
        source_item=source_item_response,
        items=items,
        feedback=feedback_summary,
        family_ratings=family_ratings_list,
        family_rating_average=family_rating_average,
        family_rating_count=family_rating_count,
        created_at=outfit.created_at,
    )


@router.post("/generate/{item_id}", response_model=GeneratePairingsResponse)
async def generate_pairings(
    item_id: UUID,
    request: GeneratePairingsRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> GeneratePairingsResponse:
    service = PairingService(db)

    try:
        pairings = await service.generate_pairings(
            user=current_user,
            source_item_id=item_id,
            num_pairings=request.num_pairings,
        )
    except InsufficientItemsError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INSUFFICIENT_ITEMS_FOR_PAIRING") from e
    except AIDisabledError:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "AI_PAIRINGS_DISABLED",
            "Internal AI is disabled; pairings are deferred to an external agent.",
        ) from None
    except AIGenerationError as e:
        logger.error(f"AI pairing generation error: {e}")
        raise http_error(status.HTTP_503_SERVICE_UNAVAILABLE, e, "AI_SERVICE_UNAVAILABLE") from e
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INVALID_INPUT") from e

    return GeneratePairingsResponse(
        generated=len(pairings),
        pairings=[pairing_to_response(p) for p in pairings],
    )


@router.get("", response_model=PairingListResponse)
async def list_pairings(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    pagination: Annotated[PaginationParams, Depends()],
    source_type: str | None = Query(None, description="Filter by source item type"),
    item_id: UUID | None = Query(None, description="Pairings that contain this item"),
) -> PairingListResponse:
    service = PairingService(db)
    pairings, total = await service.get_all_pairings(
        user_id=current_user.id,
        page=pagination.page,
        page_size=pagination.page_size,
        source_type=source_type,
        item_id=item_id,
    )

    return PairingListResponse(
        pairings=[pairing_to_response(p) for p in pairings],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
        has_more=pagination.has_more(total),
    )


@router.get("/item/{item_id}", response_model=PairingListResponse)
async def list_item_pairings(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    pagination: Annotated[PaginationParams, Depends()],
) -> PairingListResponse:
    service = PairingService(db)
    pairings, total = await service.get_pairings_for_item(
        user_id=current_user.id,
        source_item_id=item_id,
        page=pagination.page,
        page_size=pagination.page_size,
    )

    return PairingListResponse(
        pairings=[pairing_to_response(p) for p in pairings],
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
        has_more=pagination.has_more(total),
    )


class PairingCreateRequest(OutfitAttributeFields):
    model_config = ConfigDict(extra="forbid")

    items: list[UUID] = Field(
        min_length=1, max_length=20, description="Partner items to pair with the source item"
    )
    scheduled_for: date | None = Field(
        default=None, description="Defaults to the user's current date"
    )
    reasoning: Annotated[str | None, Field(max_length=MAX_AUTHORING_TEXT_LENGTH)] = None
    style_notes: Annotated[str | None, Field(max_length=MAX_AUTHORING_TEXT_LENGTH)] = None


@router.post("/item/{item_id}", response_model=PairingResponse, status_code=status.HTTP_201_CREATED)
async def create_external_pairing(
    item_id: UUID,
    request: PairingCreateRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> PairingResponse:
    """Persist an externally-authored pairing; available regardless of the AI flags."""
    await rate_limit_by_user(
        str(current_user.id), "external_pairing", max_requests=20, window_seconds=60
    )

    source_item = await PairingService(db).get_source_item(current_user.id, item_id)
    if not source_item:
        raise CodedHTTPException(
            status.HTTP_404_NOT_FOUND,
            "SOURCE_ITEM_UNAVAILABLE",
            "Source item not found or not available",
        )

    service = ExternalOutfitService(db)
    try:
        outfit = await service.create_pairing(
            user=current_user,
            source_item_id=item_id,
            item_ids=request.items,
            scheduled_for=request.scheduled_for,
            reasoning=request.reasoning,
            style_notes=request.style_notes,
            seasons=request.resolved_seasons(),
            formality=request.formality,
            palette=request.palette,
            notes=request.notes,
        )
    except ItemOwnershipError:
        raise CodedHTTPException(
            status.HTTP_403_FORBIDDEN,
            "OUTFIT_ITEM_OWNERSHIP",
            "One or more items do not belong to you",
        ) from None
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INVALID_INPUT") from e

    await db.commit()

    full = await service.get_full_outfit(outfit.id)
    return pairing_to_response(full)


@router.delete("/{pairing_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_pairing(
    pairing_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    # Locked so that a photo being uploaded is stored, and so deleted below, before this reads it.
    query = (
        select(Outfit)
        .where(
            and_(
                Outfit.id == pairing_id,
                Outfit.user_id == current_user.id,
                PAIRING_SOURCE_CLAUSE,
            )
        )
        .with_for_update()
    )

    result = await db.execute(query)
    pairing = result.scalar_one_or_none()

    if not pairing:
        raise CodedHTTPException(
            status.HTTP_404_NOT_FOUND, "PAIRING_NOT_FOUND", "Pairing not found"
        )

    photos = all_photo_paths(pairing)
    await db.delete(pairing)
    await db.commit()
    await asyncio.to_thread(delete_photo_files, photos)
