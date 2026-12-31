from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.home import Closet, Home
from app.models.item import ClothingItem
from app.models.user import User
from app.schemas.home import HomeCreate, HomeUpdate
from app.utils.errors import Coded
from app.utils.timezone import is_valid_timezone

MAX_HOMES = 20
MAX_CLOSETS_PER_HOME = 50

# Stored on both the home and, for the current one, the user.
PLACE_FIELDS = ("timezone", "location_lat", "location_lon", "location_name")


class HomeNotFoundError(Coded, ValueError):
    code = "HOME_NOT_FOUND"


class ClosetNotFoundError(Coded, ValueError):
    code = "CLOSET_NOT_FOUND"


class HomeLimitError(Coded, ValueError):
    code = "HOME_LIMIT_REACHED"


class LastHomeError(Coded, ValueError):
    code = "LAST_HOME"


class InvalidTimezoneError(Coded, ValueError):
    code = "INVALID_TIMEZONE"


def _require_known_timezone(name: str) -> None:
    if not is_valid_timezone(name):
        raise InvalidTimezoneError("timezone must be an IANA timezone name such as Europe/London")


def kept_at_home(home_id: UUID | None) -> ColumnElement[bool]:
    """Items that can be worn from this home. One without a home counts as being everywhere."""
    if home_id is None:
        return true()
    return or_(ClothingItem.home_id == home_id, ClothingItem.home_id.is_(None))


class HomeService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get(self, user_id: UUID, home_id: UUID) -> Home:
        home = (
            await self.db.execute(
                select(Home)
                .where(Home.id == home_id, Home.user_id == user_id)
                .options(selectinload(Home.closets))
            )
        ).scalar_one_or_none()
        if home is None:
            raise HomeNotFoundError("Home not found")
        return home

    async def list_for(self, user_id: UUID) -> list[Home]:
        result = await self.db.execute(
            select(Home)
            .where(Home.user_id == user_id)
            .options(selectinload(Home.closets))
            .order_by(Home.created_at, Home.id)
            .execution_options(populate_existing=True)
        )
        return list(result.scalars().all())

    async def item_counts(self, user_id: UUID) -> tuple[dict[UUID, int], dict[UUID, int]]:
        """Items in use, by home and by closet."""
        rows = await self.db.execute(
            select(ClothingItem.home_id, ClothingItem.closet_id, func.count())
            .where(ClothingItem.user_id == user_id, ClothingItem.is_archived.is_(False))
            .group_by(ClothingItem.home_id, ClothingItem.closet_id)
        )
        homes: dict[UUID, int] = {}
        closets: dict[UUID, int] = {}
        for home_id, closet_id, count in rows.all():
            homes[home_id] = homes.get(home_id, 0) + count
            if closet_id is not None:
                closets[closet_id] = count
        return homes, closets

    async def _lock_user(self, user: User) -> None:
        # Adding, choosing and deleting homes all start here, so that two at once cannot delete
        # the last home or leave the user on one that is gone.
        await self.db.execute(select(User.id).where(User.id == user.id).with_for_update())
        await self.db.refresh(user)

    async def create(self, user: User, data: HomeCreate) -> Home:
        if data.timezone is not None:
            _require_known_timezone(data.timezone)
        await self._lock_user(user)
        count = await self.db.scalar(
            select(func.count()).select_from(Home).where(Home.user_id == user.id)
        )
        if count >= MAX_HOMES:
            raise HomeLimitError(f"Maximum of {MAX_HOMES} homes", limit=MAX_HOMES)
        values = data.model_dump()
        values["timezone"] = values["timezone"] or user.timezone
        home = Home(user_id=user.id, **values)
        self.db.add(home)
        await self.db.flush()
        if user.current_home_id is None:
            await self._make_current(user, home)
        return home

    async def update(self, user: User, home_id: UUID, data: HomeUpdate) -> Home:
        home = await self.get(user.id, home_id)
        values = data.model_dump(exclude_unset=True)
        # Neither can be cleared: null means "no change".
        for field in ("name", "timezone"):
            if values.get(field, "") is None:
                del values[field]
        # A zone stored before validation existed may be sent back unchanged.
        if values.get("timezone", home.timezone) != home.timezone:
            _require_known_timezone(values["timezone"])
        for field, value in values.items():
            setattr(home, field, value)
        if user.current_home_id == home.id:
            self._mirror_on_user(user, home)
        await self.db.flush()
        return home

    async def select(self, user: User, home_id: UUID) -> Home:
        await self._lock_user(user)
        home = await self.get(user.id, home_id)
        await self._make_current(user, home)
        return home

    async def delete(self, user: User, home_id: UUID, move_items_to: UUID | None = None) -> None:
        """Delete a home and move its items, to the current home unless told otherwise."""
        await self._lock_user(user)
        home = await self.get(user.id, home_id)
        others = [h for h in await self.list_for(user.id) if h.id != home.id]
        if not others:
            raise LastHomeError("The last home cannot be deleted")
        if move_items_to is not None:
            target = next((h for h in others if h.id == move_items_to), None)
            if target is None:
                raise HomeNotFoundError("Home not found")
        else:
            target = next((h for h in others if h.id == user.current_home_id), others[0])

        await self.db.execute(
            update(ClothingItem)
            .where(ClothingItem.user_id == user.id, ClothingItem.home_id == home.id)
            .values(home_id=target.id, closet_id=None)
        )
        if user.current_home_id == home.id:
            await self._make_current(user, target)
        await self.db.delete(home)
        await self.db.flush()

    async def add_closet(self, user_id: UUID, home_id: UUID, name: str) -> Closet:
        home = await self.get(user_id, home_id)
        if len(home.closets) >= MAX_CLOSETS_PER_HOME:
            raise HomeLimitError(
                f"Maximum of {MAX_CLOSETS_PER_HOME} closets per home",
                code="CLOSET_LIMIT_REACHED",
                limit=MAX_CLOSETS_PER_HOME,
            )
        closet = Closet(home_id=home.id, name=name)
        self.db.add(closet)
        await self.db.flush()
        return closet

    async def get_closet(self, user_id: UUID, home_id: UUID, closet_id: UUID) -> Closet:
        closet = (
            await self.db.execute(
                select(Closet)
                .join(Home, Closet.home_id == Home.id)
                .where(Closet.id == closet_id, Home.id == home_id, Home.user_id == user_id)
            )
        ).scalar_one_or_none()
        if closet is None:
            raise ClosetNotFoundError("Closet not found")
        return closet

    async def move_items(
        self, user_id: UUID, item_ids: list[UUID], home_id: UUID, closet_id: UUID | None
    ) -> int:
        await self.get(user_id, home_id)
        if closet_id is not None:
            await self.get_closet(user_id, home_id, closet_id)
        result = await self.db.execute(
            update(ClothingItem)
            .where(ClothingItem.id.in_(item_ids), ClothingItem.user_id == user_id)
            .values(home_id=home_id, closet_id=closet_id)
        )
        return result.rowcount

    async def _make_current(self, user: User, home: Home) -> None:
        user.current_home_id = home.id
        self._mirror_on_user(user, home)
        await self.db.flush()

    @staticmethod
    def _mirror_on_user(user: User, home: Home) -> None:
        for field in PLACE_FIELDS:
            setattr(user, field, getattr(home, field))

    async def save_user_place(self, user: User) -> None:
        """Copy a location or timezone saved on the profile to the current home."""
        if user.current_home_id is None:
            return
        home = await self.get(user.id, user.current_home_id)
        for field in PLACE_FIELDS:
            setattr(home, field, getattr(user, field))
        await self.db.flush()
