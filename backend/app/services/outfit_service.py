from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import TypeVar
from uuid import UUID

from fastapi import status
from sqlalchemy import ColumnElement, Select, Subquery, and_, exists, func, or_, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.item import ClothingItem
from app.models.outfit import (
    PAIRING_SOURCE_CLAUSE,
    FamilyOutfitRating,
    Outfit,
    OutfitItem,
    OutfitSource,
    OutfitStatus,
    UserFeedback,
)
from app.models.user import User
from app.schemas.outfit import ALL_SEASON
from app.utils.errors import CodedHTTPException


class OutfitSort(StrEnum):
    least_worn = "least_worn"
    worn_longest_ago = "worn_longest_ago"


@dataclass
class OutfitListFilters:
    user_id: UUID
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
    family_member_view: bool = False
    search: str | None = None
    occasions: list[str] | None = None
    cloned_from_outfit_id: UUID | None = None
    item_id: UUID | None = None
    is_pairing: bool | None = None
    season: str | None = None
    sort_by: OutfitSort | None = None


E = TypeVar("E", bound=StrEnum)


def _worn_feedback() -> ColumnElement[bool]:
    return and_(UserFeedback.worn_at.is_not(None), UserFeedback.actually_worn.is_not(False))


def worn_outfit_clause() -> ColumnElement[bool]:
    return Outfit.feedback.has(_worn_feedback())


def parse_enum_csv(raw: str, enum_type: type[E]) -> tuple[list[E], list[str]]:
    parsed: list[E] = []
    unknown: list[str] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            parsed.append(enum_type(token))
        except ValueError:
            unknown.append(token)
    return parsed, unknown


@dataclass(frozen=True)
class WearStats:
    count: int = 0
    last_worn_at: date | None = None


def _wears() -> Subquery:
    # An outfit's wears are its own worn record plus the worn copies made from it by wear-today.
    own = (
        select(Outfit.id.label("outfit_id"), UserFeedback.worn_at)
        .join(UserFeedback, UserFeedback.outfit_id == Outfit.id)
        .where(_worn_feedback())
    )
    copies = (
        select(Outfit.cloned_from_outfit_id.label("outfit_id"), UserFeedback.worn_at)
        .join(UserFeedback, UserFeedback.outfit_id == Outfit.id)
        .where(
            Outfit.cloned_from_outfit_id.is_not(None),
            Outfit.scheduled_for.is_not(None),
            _worn_feedback(),
        )
    )
    return union_all(own, copies).subquery("wears")


def _wear_aggregates(wears: Subquery):
    return func.count(), func.max(wears.c.worn_at)


def _order_clauses(sort: OutfitSort | None) -> list:
    default = [Outfit.created_at.desc(), Outfit.id.asc()]
    if sort is None:
        return default
    wears = _wears()
    count, last_worn_at = _wear_aggregates(wears)
    belongs_to_outfit = wears.c.outfit_id == Outfit.id
    wear_count = select(count).where(belongs_to_outfit).scalar_subquery()
    last_worn = select(last_worn_at).where(belongs_to_outfit).scalar_subquery()
    if sort is OutfitSort.least_worn:
        return [wear_count.asc(), last_worn.asc().nulls_first(), *default]
    return [last_worn.asc().nulls_first(), *default]


def _escape_like(term: str) -> str:
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class OutfitService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def set_status(self, outfit_id: UUID, user_id: UUID, new_status: OutfitStatus) -> Outfit:
        result = await self.db.execute(
            select(Outfit).where(and_(Outfit.id == outfit_id, Outfit.user_id == user_id))
        )
        outfit = result.scalar_one_or_none()

        if not outfit:
            raise CodedHTTPException(
                status.HTTP_404_NOT_FOUND, "OUTFIT_NOT_FOUND", "Outfit not found"
            )

        outfit.status = new_status
        outfit.responded_at = datetime.utcnow()
        await self.db.commit()

        refreshed = await self.db.execute(
            select(Outfit)
            .where(Outfit.id == outfit_id)
            .options(
                selectinload(Outfit.items).selectinload(OutfitItem.item),
                selectinload(Outfit.feedback),
                selectinload(Outfit.family_ratings).selectinload(FamilyOutfitRating.user),
            )
        )
        return refreshed.scalar_one()

    def _build_filter_clauses(self, filters: OutfitListFilters) -> list:
        clauses = [Outfit.user_id == filters.user_id]

        if filters.family_member_view:
            clauses.append(Outfit.scheduled_for.is_not(None))

        if filters.status:
            parsed_statuses, _ = parse_enum_csv(filters.status, OutfitStatus)
            if len(parsed_statuses) == 1:
                clauses.append(Outfit.status == parsed_statuses[0])
            elif parsed_statuses:
                clauses.append(Outfit.status.in_(parsed_statuses))

        if filters.occasion:
            clauses.append(Outfit.occasion == filters.occasion)

        if filters.date_from:
            clauses.append(Outfit.scheduled_for >= filters.date_from)

        if filters.date_to:
            clauses.append(Outfit.scheduled_for <= filters.date_to)

        if filters.source:
            source_values, _ = parse_enum_csv(filters.source, OutfitSource)
            if len(source_values) == 1:
                clauses.append(Outfit.source == source_values[0])
            elif source_values:
                clauses.append(Outfit.source.in_(source_values))

        if filters.is_lookbook is True:
            clauses.append(Outfit.scheduled_for.is_(None))
        elif filters.is_lookbook is False:
            clauses.append(Outfit.scheduled_for.is_not(None))

        if filters.is_replacement is True:
            clauses.append(Outfit.replaces_outfit_id.is_not(None))
        elif filters.is_replacement is False:
            clauses.append(Outfit.replaces_outfit_id.is_(None))

        if filters.has_source_item is True:
            clauses.append(Outfit.source_item_id.is_not(None))
        elif filters.has_source_item is False:
            clauses.append(Outfit.source_item_id.is_(None))

        if filters.worn is not None:
            worn = worn_outfit_clause()
            clauses.append(worn if filters.worn else ~worn)

        if filters.not_worn is not None:
            wears = _wears()
            ever_worn = exists().where(wears.c.outfit_id == Outfit.id)
            clauses.append(~ever_worn if filters.not_worn else ever_worn)

        if filters.item_type:
            clauses.append(Outfit.source_item.has(ClothingItem.type == filters.item_type))

        # Occasions match too because unnamed outfits are titled by their translated occasion;
        # the client sends the occasion keys whose label contains the search term.
        search_matches = []
        if filters.search:
            search_matches.append(
                Outfit.name.ilike(f"%{_escape_like(filters.search)}%", escape="\\")
            )
        if filters.occasions:
            search_matches.append(Outfit.occasion.in_(filters.occasions))
        if search_matches:
            clauses.append(or_(*search_matches))

        if filters.cloned_from_outfit_id is not None:
            clauses.append(Outfit.cloned_from_outfit_id == filters.cloned_from_outfit_id)

        if filters.item_id is not None:
            clauses.append(Outfit.items.any(OutfitItem.item_id == filters.item_id))

        if filters.season is not None:
            # An all-season outfit suits every season.
            clauses.append(Outfit.seasons.overlap([filters.season, ALL_SEASON]))

        if filters.is_pairing is True:
            clauses.append(PAIRING_SOURCE_CLAUSE)
        elif filters.is_pairing is False:
            clauses.append(~PAIRING_SOURCE_CLAUSE)

        return clauses

    async def get_ids_by_filter(
        self,
        filters: OutfitListFilters,
        excluded_ids: list[UUID] | None = None,
        after_id: UUID | None = None,
        limit: int | None = None,
    ) -> list[UUID]:
        clauses = self._build_filter_clauses(filters)
        if excluded_ids:
            clauses.append(Outfit.id.notin_(excluded_ids))
        if after_id is not None:
            clauses.append(Outfit.id > after_id)

        # invariant: a capped bulk delete resumes with after_id, so the order
        # has to be total and stable across requests.
        query = select(Outfit.id).where(and_(*clauses)).order_by(Outfit.id.asc())
        if limit is not None:
            query = query.limit(limit)

        result = await self.db.execute(query)
        return list(result.scalars().all())

    async def list_with_filters(
        self, filters: OutfitListFilters, page: int, page_size: int
    ) -> tuple[list[Outfit], int]:
        clauses = self._build_filter_clauses(filters)

        count_query: Select = select(func.count()).select_from(Outfit).where(and_(*clauses))
        total = (await self.db.execute(count_query)).scalar_one()

        query = (
            select(Outfit)
            .where(and_(*clauses))
            .options(
                selectinload(Outfit.items).selectinload(OutfitItem.item),
                selectinload(Outfit.feedback),
                selectinload(Outfit.family_ratings).selectinload(FamilyOutfitRating.user),
            )
            .order_by(*_order_clauses(filters.sort_by))
            .offset((page - 1) * page_size)
            .limit(page_size)
        )

        result = await self.db.execute(query)
        outfits = list(result.scalars().all())
        return outfits, total

    async def get_wear_stats(self, outfit_ids: Iterable[UUID]) -> dict[UUID, WearStats]:
        ids = list(dict.fromkeys(outfit_ids))
        if not ids:
            return {}
        wears = _wears()
        result = await self.db.execute(
            select(wears.c.outfit_id, *_wear_aggregates(wears))
            .where(wears.c.outfit_id.in_(ids))
            .group_by(wears.c.outfit_id)
        )
        stats = {outfit_id: WearStats() for outfit_id in ids}
        for outfit_id, count, last_worn_at in result.all():
            stats[outfit_id] = WearStats(count=count, last_worn_at=last_worn_at)
        return stats

    async def verify_family_access(self, current_user: User, family_member_id: UUID) -> UUID:
        if not current_user.family_id:
            raise CodedHTTPException(
                status.HTTP_403_FORBIDDEN,
                "NOT_IN_FAMILY",
                "You must be in a family to view family member outfits",
            )
        member_result = await self.db.execute(
            select(User).where(User.id == family_member_id, User.is_active == True)  # noqa: E712
        )
        member = member_result.scalar_one_or_none()
        if not member or member.family_id != current_user.family_id:
            raise CodedHTTPException(
                status.HTTP_403_FORBIDDEN, "MEMBER_NOT_IN_FAMILY", "User is not in your family"
            )
        return family_member_id
