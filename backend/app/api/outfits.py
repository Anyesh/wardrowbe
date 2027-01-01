import asyncio
import logging
from datetime import date, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    computed_field,
    field_validator,
    model_validator,
)
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.pagination import PaginationParams
from app.config import get_settings
from app.database import DbSession
from app.models.item import ClothingItem
from app.models.outfit import (
    FamilyOutfitRating,
    Outfit,
    OutfitItem,
    OutfitSource,
    OutfitStatus,
    TimeOfDay,
    UserFeedback,
)
from app.models.user import User
from app.schemas.outfit import (
    MAX_AUTHORING_TEXT_LENGTH,
    BoardLayout,
    BoardPlacement,
    Occasion,
    OutfitAttributeFields,
    Season,
    Seasons,
    stored_occasion_or_default,
)
from app.services.ai_service import AIDisabledError
from app.services.calendar_service import (
    CalendarError,
    CalendarEvent,
    CalendarEventNotFoundError,
    CalendarService,
)
from app.services.external_outfit_service import ExternalOutfitService
from app.services.image_service import ImageService
from app.services.item_service import ItemService
from app.services.learning_service import LearningService
from app.services.outfit_photos import (
    PHOTO_PREFIX,
    PHOTO_SIZES,
    PhotoKind,
    PhotoPaths,
    all_photo_paths,
    delete_photo_files,
    photo_paths,
)
from app.services.outfit_service import (
    OutfitListFilters,
    OutfitService,
    OutfitSort,
    parse_enum_csv,
    worn_outfit_clause,
)
from app.services.recommendation_service import (
    AIRecommendationError,
    InsufficientWardrobeError,
    RecommendationService,
)
from app.services.studio_service import (
    ItemOwnershipError,
    OutfitNotTemplateError,
    OutfitWornImmutableError,
    StudioService,
)
from app.services.suggestion_cache import clear_suggestions
from app.services.weather_service import WeatherData
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException, http_error
from app.utils.rate_limit import rate_limit_by_user
from app.utils.scales import RATING_MAX, RATING_MIN
from app.utils.signed_urls import sign_optional
from app.utils.timezone import WornDateInFutureError, get_user_today
from app.utils.uploads import UploadTooLargeError, read_upload_within_limit

logger = logging.getLogger(__name__)

_RATING_RANGE = f"{RATING_MIN}-{RATING_MAX}"
MAX_SEARCH_OCCASIONS = 50


router = APIRouter(prefix="/outfits", tags=["Outfits"])


class WeatherOverrideRequest(BaseModel):
    temperature: float = Field(description="Temperature in Celsius")
    feels_like: float | None = Field(None, description="Feels like temperature")
    condition: str = Field(default="unknown", description="Weather condition")
    precipitation_chance: int = Field(default=0, ge=0, le=100)
    humidity: int = Field(default=50, ge=0, le=100)

    def to_weather(self) -> WeatherData:
        return WeatherData(
            temperature=self.temperature,
            feels_like=self.temperature if self.feels_like is None else self.feels_like,
            humidity=self.humidity,
            precipitation_chance=self.precipitation_chance,
            precipitation_mm=0,
            wind_speed=0,
            condition=self.condition,
            condition_code=0,
            is_day=True,
            uv_index=0,
            timestamp=datetime.utcnow(),
        )


def _default_occasion(user: User) -> str:
    return stored_occasion_or_default(
        user.preferences.default_occasion if user.preferences else None
    )


async def _requested_event(
    db: AsyncSession, user: User, event_id: str | None
) -> CalendarEvent | None:
    if event_id is None:
        return None
    try:
        return await CalendarService(db).get_event(user, event_id)
    except CalendarEventNotFoundError as e:
        raise http_error(status.HTTP_404_NOT_FOUND, e, "CALENDAR_EVENT_NOT_FOUND") from None
    except CalendarError as e:
        raise http_error(status.HTTP_502_BAD_GATEWAY, e, "CALENDAR_UNAVAILABLE") from None


def _day_to_dress_for(user: User, event: CalendarEvent | None) -> date | None:
    # An event that began yesterday and is still going on is dressed for today.
    return max(event.starts_at.date(), get_user_today(user)) if event else None


class SuggestRequest(BaseModel):
    occasion: Occasion | None = None
    time_of_day: TimeOfDay | None = None
    weather_override: WeatherOverrideRequest | None = None
    exclude_items: list[UUID] = Field(default_factory=list, description="Items to exclude")
    include_items: list[UUID] = Field(default_factory=list, description="Items to include")
    calendar_event_id: str | None = Field(
        None,
        max_length=64,
        description="An event of GET /calendar to dress for. Its occasion, time of day and "
        "date are used where the request leaves them out",
    )


class OutfitItemResponse(BaseModel):
    id: UUID
    type: str
    subtype: str | None = None
    name: str | None = None
    primary_color: str | None = None
    colors: list[str] = []
    image_path: str | None = None
    medium_path: str | None = None
    thumbnail_path: str | None = None
    layer_type: str | None = None
    position: int
    board: BoardPlacement | None = None

    @computed_field
    @property
    def image_url(self) -> str | None:
        return sign_optional(self.image_path)

    @computed_field
    @property
    def medium_url(self) -> str | None:
        return sign_optional(self.medium_path)

    @computed_field
    @property
    def thumbnail_url(self) -> str | None:
        return sign_optional(self.thumbnail_path)


class WoreInsteadItem(BaseModel):
    id: UUID
    type: str
    name: str | None = None
    thumbnail_path: str | None = None

    @computed_field
    @property
    def thumbnail_url(self) -> str | None:
        return sign_optional(self.thumbnail_path)


class FeedbackSummary(BaseModel):
    rating: int | None = None
    comment: str | None = None
    worn_at: date | None = None
    actually_worn: bool | None = None
    wore_instead_items: list[WoreInsteadItem] | None = None


class FamilyRatingRequest(BaseModel):
    rating: int = Field(ge=RATING_MIN, le=RATING_MAX, description=f"Rating {_RATING_RANGE}")
    comment: str | None = Field(None, max_length=500)


class FamilyRatingResponse(BaseModel):
    id: UUID
    user_id: UUID
    user_display_name: str
    user_avatar_url: str | None = None
    rating: int
    comment: str | None = None
    created_at: datetime


class OutfitResponse(BaseModel):
    id: UUID
    occasion: str
    scheduled_for: date | None = None
    status: str
    name: str | None = None
    replaces_outfit_id: UUID | None = None
    cloned_from_outfit_id: UUID | None = None
    source: str
    reasoning: str | None = None
    style_notes: str | None = None
    seasons: list[str] = Field(default_factory=list)
    season: str | None = Field(None, description="Deprecated: the first of seasons")
    formality: str | None = None
    palette: list[str] | None = None
    notes: str | None = None
    highlights: list[str] | None = None
    weather: dict | None = None
    items: list[OutfitItemResponse]
    feedback: FeedbackSummary | None = None
    family_ratings: list[FamilyRatingResponse] | None = None
    family_rating_average: float | None = None
    family_rating_count: int | None = None
    is_starter_suggestion: bool = False
    wear_count: int | None = None
    last_worn_at: date | None = None
    # The photo of the look laid out, and the one taken wearing it.
    photo_url: str | None = None
    photo_medium_url: str | None = None
    photo_thumbnail_url: str | None = None
    worn_photo_url: str | None = None
    worn_photo_medium_url: str | None = None
    worn_photo_thumbnail_url: str | None = None
    created_at: datetime


class OutfitListResponse(BaseModel):
    outfits: list[OutfitResponse]
    total: int
    page: int
    page_size: int
    has_more: bool


class BulkOutfitFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str | None = None
    occasion: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    source: str | None = None
    is_lookbook: bool | None = None
    is_replacement: bool | None = None
    has_source_item: bool | None = None
    worn: bool | None = None
    not_worn: bool | None = None
    item_type: str | None = None
    search: str | None = None
    occasions: Annotated[list[str] | None, Field(max_length=MAX_SEARCH_OCCASIONS)] = None
    cloned_from_outfit_id: UUID | None = None
    item_id: UUID | None = None
    is_pairing: bool | None = None
    season: Season | None = None

    @field_validator("status", "source")
    @classmethod
    def _every_value_is_known(cls, value: str | None, info: ValidationInfo) -> str | None:
        enum_type = OutfitStatus if info.field_name == "status" else OutfitSource
        if value is not None:
            _, unknown = parse_enum_csv(value, enum_type)
            if unknown:
                raise ValueError(f"Unknown {info.field_name}: {', '.join(unknown)}")
        return value


class BulkDeleteOutfitsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Explicit selection
    outfit_ids: list[UUID] | None = None

    # Select all with exceptions
    select_all: bool = False
    excluded_ids: list[UUID] | None = None
    filters: BulkOutfitFilters | None = None

    # Cursor into a select_all walk; see BulkSelectionRequest in schemas/item.py
    # for why a capped select_all is resumed rather than rejected.
    after_id: UUID | None = None

    def model_post_init(self, __context):
        if not self.select_all and not self.outfit_ids:
            raise ValueError("Either outfit_ids or select_all=True must be provided")
        if self.select_all and self.outfit_ids:
            raise ValueError("Cannot use both outfit_ids and select_all")


class BulkDeleteOutfitsResponse(BaseModel):
    deleted: int
    failed: int
    errors: list[str] = Field(default_factory=list)
    next_cursor: UUID | None = None
    has_more: bool = False


class FeedbackRequest(BaseModel):
    accepted: bool | None = Field(None, description="Whether outfit was accepted")
    rating: int | None = Field(
        None, ge=RATING_MIN, le=RATING_MAX, description=f"Overall rating {_RATING_RANGE}"
    )
    comfort_rating: int | None = Field(
        None, ge=RATING_MIN, le=RATING_MAX, description=f"Comfort rating {_RATING_RANGE}"
    )
    style_rating: int | None = Field(
        None, ge=RATING_MIN, le=RATING_MAX, description=f"Style rating {_RATING_RANGE}"
    )
    comment: str | None = Field(None, max_length=1000, description="Optional comment")
    worn: bool | None = Field(None, description="Whether the outfit was worn")
    worn_with_modifications: bool | None = Field(
        None, description="If worn, whether modifications were made"
    )
    modification_notes: str | None = Field(None, max_length=500)
    actually_worn: bool | None = Field(
        None, description="Did user actually wear this recommendation?"
    )
    wore_instead_items: list[UUID] | None = Field(
        None, description="Item IDs user wore instead of recommendation"
    )

    @model_validator(mode="after")
    def _worn_answers_agree(self) -> "FeedbackRequest":
        if self.worn and self.actually_worn is False:
            raise ValueError("worn and actually_worn=false contradict each other")
        return self


class FeedbackResponse(BaseModel):
    id: UUID
    outfit_id: UUID
    accepted: bool | None = None
    rating: int | None = None
    comfort_rating: int | None = None
    style_rating: int | None = None
    comment: str | None = None
    worn_at: date | None = None
    worn_with_modifications: bool = False
    modification_notes: str | None = None
    actually_worn: bool | None = None
    wore_instead_items: list[UUID] | None = None
    created_at: datetime


async def fetch_wore_instead_items_map(
    db: AsyncSession, outfits: list[Outfit], user_id: UUID | None = None
) -> dict[str, list[WoreInsteadItem]]:
    all_item_ids: set[UUID] = set()
    outfit_to_item_ids: dict[str, list[str]] = {}

    for outfit in outfits:
        if outfit.feedback and outfit.feedback.wore_instead_items:
            item_ids: list[str] = []
            for item_data in outfit.feedback.wore_instead_items:
                try:
                    if isinstance(item_data, dict):
                        item_id = item_data.get("item_id", "")
                    else:
                        item_id = str(item_data)
                    if item_id:
                        item_ids.append(item_id)
                        all_item_ids.add(UUID(item_id))
                except (ValueError, TypeError, KeyError):
                    continue
            outfit_to_item_ids[str(outfit.id)] = item_ids

    if not all_item_ids:
        return {}

    query = select(ClothingItem).where(ClothingItem.id.in_(all_item_ids))
    if user_id is not None:
        query = query.where(ClothingItem.user_id == user_id)
    result = await db.execute(query)
    items_by_id = {str(item.id): item for item in result.scalars().all()}

    wore_instead_map: dict[str, list[WoreInsteadItem]] = {}
    for outfit_id, item_ids in outfit_to_item_ids.items():
        wore_items = []
        for item_id in item_ids:
            if item_id in items_by_id:
                item = items_by_id[item_id]
                wore_items.append(
                    WoreInsteadItem(
                        id=item.id,
                        type=item.type,
                        name=item.name,
                        thumbnail_path=item.thumbnail_path,
                    )
                )
        if wore_items:
            wore_instead_map[outfit_id] = wore_items

    return wore_instead_map


def _board_placement(outfit_item: OutfitItem) -> BoardPlacement | None:
    values = (
        outfit_item.board_cx,
        outfit_item.board_cy,
        outfit_item.board_w,
        outfit_item.board_z,
    )
    if any(v is None for v in values):
        return None
    try:
        cx, cy, w, z = values
        return BoardPlacement(cx=cx, cy=cy, w=w, z=z)
    except ValueError:
        # A stored placement out of range reads as not laid out rather than failing the outfit.
        return None


def outfit_to_response(
    outfit: Outfit,
    wore_instead_items_map: dict[str, list[WoreInsteadItem]] | None = None,
    is_starter_suggestion: bool = False,
) -> OutfitResponse:
    items = []
    for outfit_item in sorted(outfit.items, key=lambda x: x.position):
        item = outfit_item.item
        items.append(
            OutfitItemResponse(
                id=item.id,
                type=item.type,
                subtype=item.subtype,
                name=item.name,
                primary_color=item.primary_color,
                colors=item.colors or [],
                image_path=item.image_path,
                medium_path=item.medium_path,
                thumbnail_path=item.thumbnail_path,
                layer_type=outfit_item.layer_type,
                position=outfit_item.position,
                board=_board_placement(outfit_item),
            )
        )

    feedback_summary = None
    if outfit.feedback:
        wore_instead = None
        if wore_instead_items_map and str(outfit.id) in wore_instead_items_map:
            wore_instead = wore_instead_items_map[str(outfit.id)]
        feedback_summary = FeedbackSummary(
            rating=outfit.feedback.rating,
            comment=outfit.feedback.comment,
            worn_at=outfit.feedback.worn_at,
            actually_worn=outfit.feedback.actually_worn,
            wore_instead_items=wore_instead,
        )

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
                user_display_name=(r.user.display_name or r.user.email) if r.user else "Unknown",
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

    return OutfitResponse(
        id=outfit.id,
        occasion=outfit.occasion,
        scheduled_for=outfit.scheduled_for,
        status=outfit.status.value,
        name=outfit.name,
        replaces_outfit_id=outfit.replaces_outfit_id,
        cloned_from_outfit_id=outfit.cloned_from_outfit_id,
        source=outfit.source.value,
        reasoning=outfit.reasoning,
        style_notes=outfit.style_notes,
        seasons=outfit.seasons,
        season=outfit.season,
        formality=outfit.formality,
        palette=outfit.palette,
        notes=outfit.notes,
        highlights=highlights,
        weather=outfit.weather_data,
        items=items,
        feedback=feedback_summary,
        family_ratings=family_ratings_list,
        family_rating_average=family_rating_average,
        family_rating_count=family_rating_count,
        is_starter_suggestion=is_starter_suggestion,
        photo_url=sign_optional(outfit.photo_path),
        photo_medium_url=sign_optional(outfit.photo_medium_path),
        photo_thumbnail_url=sign_optional(outfit.photo_thumbnail_path),
        worn_photo_url=sign_optional(outfit.worn_photo_path),
        worn_photo_medium_url=sign_optional(outfit.worn_photo_medium_path),
        worn_photo_thumbnail_url=sign_optional(outfit.worn_photo_thumbnail_path),
        created_at=outfit.created_at,
    )


@router.post("/suggest", response_model=OutfitResponse)
async def suggest_outfit(
    request: SuggestRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    await rate_limit_by_user(str(current_user.id), "suggest", max_requests=10, window_seconds=60)
    weather_override = request.weather_override.to_weather() if request.weather_override else None

    service = RecommendationService(db)

    event = await _requested_event(db, current_user, request.calendar_event_id)
    occasion = request.occasion or (event and event.occasion) or _default_occasion(current_user)

    try:
        outfit = await service.generate_recommendation(
            user=current_user,
            occasion=occasion,
            weather_override=weather_override,
            exclude_items=request.exclude_items,
            include_items=request.include_items,
            time_of_day=request.time_of_day or (event.time_of_day if event else None),
            scheduled_date=_day_to_dress_for(current_user, event),
            events=[event] if event else None,
        )
    except InsufficientWardrobeError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INSUFFICIENT_WARDROBE") from e
    except AIDisabledError:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "AI_SUGGESTIONS_DISABLED",
            "Internal AI is disabled; outfit suggestions are deferred to an external agent.",
        ) from None
    except AIRecommendationError as e:
        logger.error(f"AI recommendation error: {e}")
        raise http_error(status.HTTP_503_SERVICE_UNAVAILABLE, e, "AI_SERVICE_UNAVAILABLE") from e
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INVALID_INPUT") from e

    item_service = ItemService(db)
    total_items = await item_service.get_ready_item_count(current_user.id)
    is_starter = total_items <= 5

    wore_instead_map = await fetch_wore_instead_items_map(db, [outfit], user_id=current_user.id)
    return outfit_to_response(outfit, wore_instead_map, is_starter_suggestion=is_starter)


@router.post("/suggest-options", response_model=list[OutfitResponse])
async def suggest_outfit_options(
    request: SuggestRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[OutfitResponse]:
    await rate_limit_by_user(str(current_user.id), "suggest", max_requests=10, window_seconds=60)
    weather_override = request.weather_override.to_weather() if request.weather_override else None

    service = RecommendationService(db)

    event = await _requested_event(db, current_user, request.calendar_event_id)
    occasion = request.occasion or (event and event.occasion) or _default_occasion(current_user)

    try:
        outfits = await service.generate_recommendations(
            user=current_user,
            occasion=occasion,
            weather_override=weather_override,
            exclude_items=request.exclude_items,
            include_items=request.include_items,
            time_of_day=request.time_of_day or (event.time_of_day if event else None),
            scheduled_date=_day_to_dress_for(current_user, event),
            events=[event] if event else None,
            count=3,
        )
    except InsufficientWardrobeError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INSUFFICIENT_WARDROBE") from e
    except AIDisabledError:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "AI_SUGGESTIONS_DISABLED",
            "Internal AI is disabled; outfit suggestions are deferred to an external agent.",
        ) from None
    except AIRecommendationError as e:
        logger.error(f"AI recommendation error: {e}")
        raise http_error(status.HTTP_503_SERVICE_UNAVAILABLE, e, "AI_SERVICE_UNAVAILABLE") from e
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INVALID_INPUT") from e

    item_service = ItemService(db)
    total_items = await item_service.get_ready_item_count(current_user.id)
    is_starter = total_items <= 5

    wore_instead_map = await fetch_wore_instead_items_map(db, outfits, user_id=current_user.id)
    return [
        outfit_to_response(outfit, wore_instead_map, is_starter_suggestion=is_starter)
        for outfit in outfits
    ]


class SuggestionCreateRequest(OutfitAttributeFields):
    model_config = ConfigDict(extra="forbid")

    items: list[UUID] = Field(min_length=1, max_length=20)
    occasion: Occasion
    name: Annotated[str | None, Field(max_length=100)] = None
    scheduled_for: date | None = Field(
        default=None, description="Defaults to the user's current date"
    )
    reasoning: Annotated[str | None, Field(max_length=MAX_AUTHORING_TEXT_LENGTH)] = None
    style_notes: Annotated[str | None, Field(max_length=MAX_AUTHORING_TEXT_LENGTH)] = None


@router.post("/suggestions", response_model=OutfitResponse, status_code=status.HTTP_201_CREATED)
async def create_external_suggestion(
    request: SuggestionCreateRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    """Persist an externally-authored suggestion; available regardless of the AI flags."""
    await rate_limit_by_user(
        str(current_user.id), "external_suggestion", max_requests=20, window_seconds=60
    )

    service = ExternalOutfitService(db)
    try:
        outfit = await service.create_suggestion(
            user=current_user,
            item_ids=request.items,
            occasion=request.occasion,
            name=request.name,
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

    await db.commit()
    # No learning pass here, unlike the studio path: that one synthesizes accepted feedback, while
    # an authored suggestion lands pending and unrated, so process_feedback would return early.
    # Learning fires when the user actually accepts or rates it.
    await clear_suggestions(current_user.id, request.occasion)

    full = await service.get_full_outfit(outfit.id)
    return outfit_to_response(full)


@router.get("", response_model=OutfitListResponse)
async def list_outfits(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    pagination: Annotated[PaginationParams, Depends()],
    status_filter: str | None = Query(None, alias="status"),
    occasion: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    family_member_id: UUID | None = Query(None, description="View a family member's outfits"),
    source: str | None = Query(None, description="Comma-separated source enum filter"),
    is_lookbook: bool | None = Query(None, description="true for templates only"),
    is_replacement: bool | None = Query(None),
    has_source_item: bool | None = Query(None),
    worn: bool | None = Query(None, description="true for outfits with a wear date"),
    not_worn: bool | None = Query(
        None, description="true for outfits never worn, counting wears made from a template"
    ),
    item_type: str | None = Query(None),
    source_type: str | None = Query(
        None, description="Legacy alias for item_type used by /pairings"
    ),
    search: str | None = Query(None, max_length=50),
    occasions: str | None = Query(
        None, max_length=500, description="Comma-separated occasion keys the search also matches"
    ),
    cloned_from_outfit_id: UUID | None = Query(
        None, description="Filter to wear instances of a specific template"
    ),
    item_id: UUID | None = Query(None, description="Outfits that contain this item"),
    is_pairing: bool | None = Query(None, description="true for pairings only, false to omit them"),
    season: Season | None = Query(
        None, description="Outfits for this season, all-season ones included"
    ),
    sort_by: OutfitSort | None = Query(
        None, description="Wear-based order; the default is newest first"
    ),
) -> OutfitListResponse:
    service = OutfitService(db)

    target_user_id = current_user.id
    if family_member_id:
        target_user_id = await service.verify_family_access(current_user, family_member_id)

    filters = OutfitListFilters(
        user_id=target_user_id,
        status=status_filter,
        occasion=occasion,
        date_from=date_from,
        date_to=date_to,
        source=source,
        is_lookbook=is_lookbook,
        is_replacement=is_replacement,
        has_source_item=has_source_item,
        worn=worn,
        not_worn=not_worn,
        sort_by=sort_by,
        item_type=item_type or source_type,
        family_member_view=family_member_id is not None,
        search=search,
        occasions=[key.strip() for key in occasions.split(",") if key.strip()]
        if occasions
        else None,
        cloned_from_outfit_id=cloned_from_outfit_id,
        item_id=item_id,
        is_pairing=is_pairing,
        season=season,
    )

    outfits, total = await service.list_with_filters(filters, pagination.page, pagination.page_size)

    wore_instead_map = await fetch_wore_instead_items_map(db, outfits, user_id=current_user.id)

    wear_stats = await service.get_wear_stats(o.id for o in outfits)

    outfit_responses = [
        outfit_to_response(o, wore_instead_map).model_copy(
            update={
                "wear_count": wear_stats[o.id].count,
                "last_worn_at": wear_stats[o.id].last_worn_at,
            }
        )
        for o in outfits
    ]

    return OutfitListResponse(
        outfits=outfit_responses,
        total=total,
        page=pagination.page,
        page_size=pagination.page_size,
        has_more=pagination.has_more(total),
    )


@router.post("/bulk/delete", response_model=BulkDeleteOutfitsResponse)
async def bulk_delete_outfits(
    request: BulkDeleteOutfitsRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> BulkDeleteOutfitsResponse:
    service = OutfitService(db)
    deleted = 0
    failed = 0
    errors: list[str] = []
    limit = get_settings().max_bulk_action_count
    next_cursor: UUID | None = None
    has_more = False

    if request.select_all:
        list_filters = OutfitListFilters(
            user_id=current_user.id,
            **(request.filters or BulkOutfitFilters()).model_dump(),
        )
        outfit_ids = await service.get_ids_by_filter(
            list_filters,
            excluded_ids=list(request.excluded_ids) if request.excluded_ids else None,
            after_id=request.after_id,
            limit=limit + 1,
        )
        has_more = len(outfit_ids) > limit
        outfit_ids = outfit_ids[:limit]
        next_cursor = outfit_ids[-1] if has_more and outfit_ids else None
        logger.info(f"Bulk delete select_all: {len(outfit_ids)} outfits, has_more={has_more}")
    else:
        outfit_ids = request.outfit_ids or []
        if len(outfit_ids) > limit:
            raise CodedHTTPException(
                status.HTTP_400_BAD_REQUEST,
                "BULK_ACTION_LIMIT_EXCEEDED",
                f"Maximum {limit} outfits per bulk action",
                {"limit": limit},
            )

    photos: list[PhotoPaths] = []
    for outfit_id in outfit_ids:
        try:
            result = await db.execute(
                select(Outfit)
                .where(and_(Outfit.id == outfit_id, Outfit.user_id == current_user.id))
                .with_for_update()
            )
            outfit = result.scalar_one_or_none()
            if not outfit:
                errors.append(f"Outfit {outfit_id} not found or not owned by user")
                failed += 1
                continue

            outfit_photos = all_photo_paths(outfit)
            await db.delete(outfit)
            photos.extend(outfit_photos)
            deleted += 1
        except Exception as e:
            logger.error(f"Failed to delete outfit {outfit_id}: {e}")
            errors.append(f"Failed to delete outfit {outfit_id}")
            failed += 1

    await db.commit()
    await asyncio.to_thread(delete_photo_files, photos)

    return BulkDeleteOutfitsResponse(
        deleted=deleted,
        failed=failed,
        errors=errors,
        next_cursor=next_cursor,
        has_more=has_more,
    )


@router.get("/{outfit_id}", response_model=OutfitResponse)
async def get_outfit(
    outfit_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    query = (
        select(Outfit)
        .where(and_(Outfit.id == outfit_id, Outfit.user_id == current_user.id))
        .options(
            selectinload(Outfit.items).selectinload(OutfitItem.item),
            selectinload(Outfit.feedback),
            selectinload(Outfit.family_ratings).selectinload(FamilyOutfitRating.user),
        )
    )

    result = await db.execute(query)
    outfit = result.scalar_one_or_none()

    if not outfit:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found")

    return outfit_to_response(
        outfit, await fetch_wore_instead_items_map(db, [outfit], user_id=current_user.id)
    )


async def get_outfit_awaiting_response(db: AsyncSession, outfit_id: UUID, user_id: UUID) -> Outfit:
    query = (
        select(Outfit, worn_outfit_clause())
        .where(and_(Outfit.id == outfit_id, Outfit.user_id == user_id))
        .options(
            selectinload(Outfit.items).selectinload(OutfitItem.item),
            selectinload(Outfit.feedback),
            selectinload(Outfit.family_ratings).selectinload(FamilyOutfitRating.user),
        )
    )

    row = (await db.execute(query)).one_or_none()

    if not row:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found")

    outfit, is_worn = row
    if is_worn or outfit.source == OutfitSource.manual:
        raise CodedHTTPException(
            status.HTTP_409_CONFLICT,
            "OUTFIT_NOT_AWAITING_RESPONSE",
            "Outfit is worn or made in the studio and cannot be accepted or dismissed",
        )
    return outfit


@router.post("/{outfit_id}/accept", response_model=OutfitResponse)
async def accept_outfit(
    outfit_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    outfit = await get_outfit_awaiting_response(db, outfit_id, current_user.id)
    outfit.status = OutfitStatus.accepted
    outfit.responded_at = datetime.utcnow()
    await db.commit()

    return outfit_to_response(
        outfit, await fetch_wore_instead_items_map(db, [outfit], user_id=current_user.id)
    )


@router.post("/{outfit_id}/reject", response_model=OutfitResponse)
async def reject_outfit(
    outfit_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    outfit = await get_outfit_awaiting_response(db, outfit_id, current_user.id)
    outfit.status = OutfitStatus.rejected
    outfit.responded_at = datetime.utcnow()
    await db.commit()

    await clear_suggestions(current_user.id, outfit.occasion)

    return outfit_to_response(
        outfit, await fetch_wore_instead_items_map(db, [outfit], user_id=current_user.id)
    )


@router.post("/{outfit_id}/skip", response_model=OutfitResponse)
async def skip_outfit(
    outfit_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    service = OutfitService(db)
    outfit = await service.set_status(outfit_id, current_user.id, OutfitStatus.skipped)
    await clear_suggestions(current_user.id, outfit.occasion)
    return outfit_to_response(
        outfit, await fetch_wore_instead_items_map(db, [outfit], user_id=current_user.id)
    )


@router.delete("/{outfit_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_outfit(
    outfit_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    outfit = await _lock_own_outfit(db, outfit_id, current_user.id)
    photos = all_photo_paths(outfit)
    await db.delete(outfit)
    await db.commit()
    await asyncio.to_thread(delete_photo_files, photos)


@router.post("/{outfit_id}/feedback", response_model=FeedbackResponse)
async def submit_feedback(
    outfit_id: UUID,
    request: FeedbackRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> FeedbackResponse:
    query = (
        select(Outfit, worn_outfit_clause())
        .where(and_(Outfit.id == outfit_id, Outfit.user_id == current_user.id))
        .options(
            selectinload(Outfit.feedback), selectinload(Outfit.items).selectinload(OutfitItem.item)
        )
        .with_for_update(of=Outfit)
    )

    row = (await db.execute(query)).one_or_none()

    if not row:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found")

    outfit, was_worn = row
    awaiting_response = not was_worn and outfit.source != OutfitSource.manual

    if outfit.feedback:
        feedback = outfit.feedback
    else:
        feedback = UserFeedback(outfit_id=outfit.id)
        outfit.feedback = feedback
        db.add(feedback)

    if request.accepted is not None and awaiting_response:
        feedback.accepted = request.accepted
        outfit.status = OutfitStatus.accepted if request.accepted else OutfitStatus.rejected
        outfit.responded_at = datetime.utcnow()

    if request.rating is not None:
        feedback.rating = request.rating
    if request.comfort_rating is not None:
        feedback.comfort_rating = request.comfort_rating
    if request.style_rating is not None:
        feedback.style_rating = request.style_rating
    if request.comment is not None:
        feedback.comment = request.comment
    if request.actually_worn is False and feedback.worn_at:
        await ItemService(db).undo_outfit_wears(current_user.id, outfit.id)
        feedback.worn_at = None
    if request.worn and feedback.actually_worn is False and request.actually_worn is None:
        feedback.actually_worn = None
    if request.worn and not feedback.worn_at:
        user_today = get_user_today(current_user)
        feedback.worn_at = user_today
        await ItemService(db).record_wears(
            current_user.id,
            [outfit_item.item_id for outfit_item in outfit.items],
            user_today,
            occasion=outfit.occasion,
            outfit_id=outfit.id,
        )
    if request.worn_with_modifications is not None:
        feedback.worn_with_modifications = request.worn_with_modifications
    if request.modification_notes is not None:
        feedback.modification_notes = request.modification_notes
    if request.actually_worn is not None:
        feedback.actually_worn = request.actually_worn
    replacement: Outfit | None = None
    if request.wore_instead_items is not None:
        feedback.wore_instead_items = [str(item_id) for item_id in request.wore_instead_items]
        if request.wore_instead_items:
            studio_service = StudioService(db)
            try:
                replacement = await studio_service.create_wore_instead(
                    user=current_user,
                    original_outfit_id=outfit_id,
                    item_ids=list(request.wore_instead_items),
                    rating=request.rating,
                    comment=request.comment,
                    scheduled_for=None,
                )
            except ItemOwnershipError:
                raise CodedHTTPException(
                    status.HTTP_403_FORBIDDEN,
                    "OUTFIT_ITEM_OWNERSHIP",
                    "One or more items do not belong to you",
                ) from None
            except WornDateInFutureError as e:
                raise http_error(status.HTTP_400_BAD_REQUEST, e, "WORN_DATE_IN_FUTURE") from None

    await db.commit()
    await db.refresh(feedback)

    await _run_learning_safely(db, outfit_id, current_user.id)
    if replacement is not None:
        await _run_learning_safely(db, replacement.id, current_user.id)

    return FeedbackResponse(
        id=feedback.id,
        outfit_id=feedback.outfit_id,
        accepted=feedback.accepted,
        rating=feedback.rating,
        comfort_rating=feedback.comfort_rating,
        style_rating=feedback.style_rating,
        comment=feedback.comment,
        worn_at=feedback.worn_at,
        worn_with_modifications=feedback.worn_with_modifications,
        modification_notes=feedback.modification_notes,
        actually_worn=feedback.actually_worn,
        wore_instead_items=[UUID(item_id) for item_id in (feedback.wore_instead_items or [])],
        created_at=feedback.created_at,
    )


@router.get("/{outfit_id}/feedback", response_model=FeedbackResponse)
async def get_feedback(
    outfit_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> FeedbackResponse:
    query = (
        select(Outfit)
        .where(and_(Outfit.id == outfit_id, Outfit.user_id == current_user.id))
        .options(selectinload(Outfit.feedback))
    )

    result = await db.execute(query)
    outfit = result.scalar_one_or_none()

    if not outfit:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found")

    if not outfit.feedback:
        raise CodedHTTPException(
            status.HTTP_404_NOT_FOUND, "FEEDBACK_NOT_FOUND", "No feedback found for this outfit"
        )

    feedback = outfit.feedback
    return FeedbackResponse(
        id=feedback.id,
        outfit_id=feedback.outfit_id,
        accepted=feedback.accepted,
        rating=feedback.rating,
        comfort_rating=feedback.comfort_rating,
        style_rating=feedback.style_rating,
        comment=feedback.comment,
        worn_at=feedback.worn_at,
        worn_with_modifications=feedback.worn_with_modifications,
        modification_notes=feedback.modification_notes,
        actually_worn=feedback.actually_worn,
        wore_instead_items=[UUID(item_id) for item_id in (feedback.wore_instead_items or [])],
        created_at=feedback.created_at,
    )


@router.post("/{outfit_id}/family-rating", response_model=FamilyRatingResponse)
async def submit_family_rating(
    outfit_id: UUID,
    request: FamilyRatingRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> FamilyRatingResponse:
    result = await db.execute(select(Outfit).where(Outfit.id == outfit_id))
    outfit = result.scalar_one_or_none()

    if not outfit:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found")

    if outfit.scheduled_for is None:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST, "OUTFIT_IS_TEMPLATE", "Cannot rate a lookbook template"
        )

    if outfit.user_id == current_user.id:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST, "CANNOT_RATE_OWN_OUTFIT", "Cannot rate your own outfit"
        )

    if not current_user.family_id or not outfit.user_id:
        raise CodedHTTPException(
            status.HTTP_403_FORBIDDEN,
            "NOT_IN_FAMILY",
            "You must be in the same family to rate outfits",
        )

    owner_result = await db.execute(
        select(User).where(User.id == outfit.user_id, User.is_active == True)  # noqa: E712
    )
    owner = owner_result.scalar_one_or_none()
    if not owner or owner.family_id != current_user.family_id:
        raise CodedHTTPException(
            status.HTTP_403_FORBIDDEN,
            "NOT_IN_FAMILY",
            "You must be in the same family to rate outfits",
        )

    existing = await db.execute(
        select(FamilyOutfitRating).where(
            and_(
                FamilyOutfitRating.outfit_id == outfit_id,
                FamilyOutfitRating.user_id == current_user.id,
            )
        )
    )
    rating = existing.scalar_one_or_none()

    if rating:
        rating.rating = request.rating
        rating.comment = request.comment
    else:
        rating = FamilyOutfitRating(
            outfit_id=outfit_id,
            user_id=current_user.id,
            rating=request.rating,
            comment=request.comment,
        )
        db.add(rating)

    await db.flush()
    await db.refresh(rating)

    return FamilyRatingResponse(
        id=rating.id,
        user_id=rating.user_id,
        user_display_name=current_user.display_name or current_user.email,
        user_avatar_url=current_user.avatar_url,
        rating=rating.rating,
        comment=rating.comment,
        created_at=rating.created_at,
    )


@router.get("/{outfit_id}/family-ratings", response_model=list[FamilyRatingResponse])
async def get_family_ratings(
    outfit_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> list[FamilyRatingResponse]:
    result = await db.execute(select(Outfit).where(Outfit.id == outfit_id))
    outfit = result.scalar_one_or_none()

    if not outfit:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found")

    if outfit.user_id != current_user.id:
        if not current_user.family_id:
            raise CodedHTTPException(status.HTTP_403_FORBIDDEN, "ACCESS_DENIED", "Access denied")
        owner_result = await db.execute(
            select(User).where(User.id == outfit.user_id, User.is_active == True)  # noqa: E712
        )
        owner = owner_result.scalar_one_or_none()
        if not owner or owner.family_id != current_user.family_id:
            raise CodedHTTPException(status.HTTP_403_FORBIDDEN, "ACCESS_DENIED", "Access denied")

    ratings_result = await db.execute(
        select(FamilyOutfitRating)
        .where(FamilyOutfitRating.outfit_id == outfit_id)
        .options(selectinload(FamilyOutfitRating.user))
        .order_by(FamilyOutfitRating.created_at.desc())
    )
    ratings = list(ratings_result.scalars().all())

    return [
        FamilyRatingResponse(
            id=r.id,
            user_id=r.user_id,
            user_display_name=r.user.display_name or r.user.email,
            user_avatar_url=r.user.avatar_url,
            rating=r.rating,
            comment=r.comment,
            created_at=r.created_at,
        )
        for r in ratings
    ]


def _check_studio_kill_switch() -> None:
    if get_settings().studio_disabled:
        raise CodedHTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "STUDIO_UNAVAILABLE",
            "Studio is temporarily unavailable. AI features still work.",
        )


class StudioCreateRequest(OutfitAttributeFields):
    model_config = ConfigDict(extra="forbid")

    items: list[UUID] = Field(min_length=1, max_length=20)
    occasion: Occasion
    name: Annotated[str | None, Field(max_length=100)] = None
    scheduled_for: date | None = None
    mark_worn: bool = False
    source_item_id: UUID | None = None
    layout: BoardLayout | None = None


class WoreInsteadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[UUID] = Field(min_length=1, max_length=20)
    rating: Annotated[int | None, Field(ge=RATING_MIN, le=RATING_MAX)] = None
    comment: Annotated[str | None, Field(max_length=1000)] = None
    scheduled_for: date | None = None


class CloneToLookbookRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)


class WearTodayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scheduled_for: date | None = None


class PatchOutfitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str | None, Field(max_length=100)] = None
    items: Annotated[list[UUID] | None, Field(min_length=1, max_length=20)] = None
    layout: BoardLayout | None = None
    seasons: Seasons | None = None


async def _run_learning_safely(db: AsyncSession, outfit_id: UUID, user_id: UUID) -> None:
    try:
        await LearningService(db).process_feedback(outfit_id, user_id)
    except Exception as e:
        logger.exception("learning process_feedback failed for outfit %s: %s", outfit_id, e)


@router.post("/studio", response_model=OutfitResponse, status_code=status.HTTP_201_CREATED)
async def create_studio_outfit(
    request: StudioCreateRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    _check_studio_kill_switch()
    await rate_limit_by_user(
        str(current_user.id), "studio_create", max_requests=20, window_seconds=60
    )

    service = StudioService(db)
    try:
        outfit = await service.create_from_scratch(
            user=current_user,
            item_ids=request.items,
            occasion=request.occasion,
            name=request.name,
            scheduled_for=request.scheduled_for,
            mark_worn=request.mark_worn,
            source_item_id=request.source_item_id,
            seasons=request.resolved_seasons(),
            formality=request.formality,
            palette=request.palette,
            notes=request.notes,
            layout=request.layout,
        )
    except ItemOwnershipError:
        raise CodedHTTPException(
            status.HTTP_403_FORBIDDEN,
            "OUTFIT_ITEM_OWNERSHIP",
            "One or more items do not belong to you",
        ) from None
    except WornDateInFutureError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "WORN_DATE_IN_FUTURE") from None

    await db.commit()
    await _run_learning_safely(db, outfit.id, current_user.id)
    await clear_suggestions(current_user.id, outfit.occasion)

    full = await service.get_full_outfit(outfit.id)
    return outfit_to_response(full)


@router.post("/{outfit_id}/wore-instead", response_model=OutfitResponse)
async def create_wore_instead_outfit(
    outfit_id: UUID,
    request: WoreInsteadRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    _check_studio_kill_switch()
    await rate_limit_by_user(
        str(current_user.id), "wore_instead", max_requests=10, window_seconds=60
    )

    service = StudioService(db)
    try:
        replacement = await service.create_wore_instead(
            user=current_user,
            original_outfit_id=outfit_id,
            item_ids=request.items,
            rating=request.rating,
            comment=request.comment,
            scheduled_for=request.scheduled_for,
        )
    except LookupError:
        raise CodedHTTPException(
            status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found"
        ) from None
    except ItemOwnershipError:
        raise CodedHTTPException(
            status.HTTP_403_FORBIDDEN,
            "OUTFIT_ITEM_OWNERSHIP",
            "One or more items do not belong to you",
        ) from None
    except WornDateInFutureError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "WORN_DATE_IN_FUTURE") from None

    await db.commit()
    await _run_learning_safely(db, replacement.id, current_user.id)
    await clear_suggestions(current_user.id, replacement.occasion)

    full = await service.get_full_outfit(replacement.id)
    return outfit_to_response(full)


@router.post("/{outfit_id}/clone-to-lookbook", response_model=OutfitResponse)
async def clone_outfit_to_lookbook(
    outfit_id: UUID,
    request: CloneToLookbookRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    _check_studio_kill_switch()
    await rate_limit_by_user(
        str(current_user.id), "clone_to_lookbook", max_requests=20, window_seconds=60
    )

    service = StudioService(db)
    try:
        clone = await service.clone_to_lookbook(
            user=current_user,
            source_outfit_id=outfit_id,
            name=request.name,
        )
    except LookupError:
        raise CodedHTTPException(
            status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found"
        ) from None

    await db.commit()
    await _run_learning_safely(db, clone.id, current_user.id)

    full = await service.get_full_outfit(clone.id)
    return outfit_to_response(full)


@router.post("/{outfit_id}/wear-today", response_model=OutfitResponse)
async def wear_outfit_today(
    outfit_id: UUID,
    request: WearTodayRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    _check_studio_kill_switch()
    await rate_limit_by_user(str(current_user.id), "wear_today", max_requests=10, window_seconds=60)

    service = StudioService(db)
    try:
        wear = await service.wear_today(
            user=current_user,
            template_id=outfit_id,
            scheduled_for=request.scheduled_for,
        )
    except LookupError:
        raise CodedHTTPException(
            status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found"
        ) from None
    except OutfitNotTemplateError:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "OUTFIT_NOT_TEMPLATE",
            "wear-today requires a lookbook template",
        ) from None
    except WornDateInFutureError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "WORN_DATE_IN_FUTURE") from None

    await db.commit()
    await _run_learning_safely(db, wear.id, current_user.id)
    await clear_suggestions(current_user.id, wear.occasion)

    full = await service.get_full_outfit(wear.id)
    return outfit_to_response(full)


@router.patch("/{outfit_id}", response_model=OutfitResponse)
async def patch_outfit_endpoint(
    outfit_id: UUID,
    request: PatchOutfitRequest,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    _check_studio_kill_switch()
    await rate_limit_by_user(
        str(current_user.id), "patch_outfit", max_requests=30, window_seconds=60
    )

    if (
        request.name is None
        and request.items is None
        and request.layout is None
        and request.seasons is None
    ):
        raise CodedHTTPException(status.HTTP_400_BAD_REQUEST, "PATCH_EMPTY", "No fields provided")

    service = StudioService(db)
    try:
        updated = await service.patch_outfit(
            user=current_user,
            outfit_id=outfit_id,
            name=request.name,
            items=request.items,
            layout=request.layout,
            seasons=request.seasons,
        )
    except LookupError:
        raise CodedHTTPException(
            status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found"
        ) from None
    except ItemOwnershipError:
        raise CodedHTTPException(
            status.HTTP_403_FORBIDDEN,
            "OUTFIT_ITEM_OWNERSHIP",
            "One or more items do not belong to you",
        ) from None
    except OutfitWornImmutableError:
        raise CodedHTTPException(
            status.HTTP_409_CONFLICT,
            "OUTFIT_WORN_IMMUTABLE",
            "Cannot modify items on a worn outfit. Create a new lookbook entry instead.",
        ) from None

    await db.commit()

    full = await service.get_full_outfit(updated.id)
    return outfit_to_response(full)


async def _lock_own_outfit(db: AsyncSession, outfit_id: UUID, user_id: UUID) -> Outfit:
    # Locked so that a photo change cannot overlap another one or the outfit's deletion and
    # leave an upload behind with nothing pointing at it.
    result = await db.execute(
        select(Outfit)
        .where(and_(Outfit.id == outfit_id, Outfit.user_id == user_id))
        .with_for_update()
    )
    outfit = result.scalar_one_or_none()
    if not outfit:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found")
    return outfit


async def _store_outfit_photo(
    db: AsyncSession,
    outfit: Outfit,
    kind: PhotoKind,
    new: dict[str, str | None],
    image_service: ImageService,
) -> OutfitResponse:
    old = photo_paths(outfit, kind)
    prefix = PHOTO_PREFIX[kind]
    for size, suffix in PHOTO_SIZES.items():
        setattr(outfit, prefix + suffix, new[size])
    try:
        await db.commit()
    except Exception:
        await asyncio.to_thread(image_service.delete_images, new)
        raise
    # The old files go only after the outfit points at the new ones.
    await asyncio.to_thread(image_service.delete_superseded, old, new)

    full = await StudioService(db).get_full_outfit(outfit.id)
    return outfit_to_response(full)


@router.put("/{outfit_id}/photos/{kind}", response_model=OutfitResponse)
async def set_outfit_photo(
    outfit_id: UUID,
    kind: PhotoKind,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
    photo: UploadFile = File(...),
) -> OutfitResponse:
    _check_studio_kill_switch()
    await rate_limit_by_user(
        str(current_user.id), "outfit_photo", max_requests=20, window_seconds=60
    )

    try:
        content = await read_upload_within_limit(photo, get_settings().max_upload_size_mb)
    except UploadTooLargeError as e:
        raise http_error(status.HTTP_413_CONTENT_TOO_LARGE, e, "IMAGE_TOO_LARGE") from None

    image_service = ImageService()
    if not image_service.validate_image(content, photo.content_type or "application/octet-stream"):
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "INVALID_IMAGE",
            "Invalid image file. Supported formats: JPEG, PNG, WebP, HEIC",
        )

    outfit = await _lock_own_outfit(db, outfit_id, current_user.id)
    try:
        stored = await image_service.process_and_store(
            user_id=current_user.id,
            image_data=content,
            original_filename=photo.filename or "upload.jpg",
        )
    except ValueError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "INVALID_IMAGE") from None

    new: dict[str, str | None] = {
        "image_path": stored["image_path"],
        "medium_path": stored["medium_path"],
        "thumbnail_path": stored["thumbnail_path"],
    }
    return await _store_outfit_photo(db, outfit, kind, new, image_service)


@router.delete("/{outfit_id}/photos/{kind}", response_model=OutfitResponse)
async def delete_outfit_photo(
    outfit_id: UUID,
    kind: PhotoKind,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> OutfitResponse:
    _check_studio_kill_switch()
    await rate_limit_by_user(
        str(current_user.id), "outfit_photo", max_requests=20, window_seconds=60
    )

    outfit = await _lock_own_outfit(db, outfit_id, current_user.id)
    return await _store_outfit_photo(
        db,
        outfit,
        kind,
        {"image_path": None, "medium_path": None, "thumbnail_path": None},
        ImageService(),
    )


@router.delete("/{outfit_id}/family-rating", status_code=status.HTTP_204_NO_CONTENT)
async def delete_family_rating(
    outfit_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> None:
    result = await db.execute(
        select(FamilyOutfitRating).where(
            and_(
                FamilyOutfitRating.outfit_id == outfit_id,
                FamilyOutfitRating.user_id == current_user.id,
            )
        )
    )
    rating = result.scalar_one_or_none()

    if not rating:
        raise CodedHTTPException(status.HTTP_404_NOT_FOUND, "RATING_NOT_FOUND", "Rating not found")

    await db.delete(rating)
    await db.flush()
