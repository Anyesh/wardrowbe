from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.database import DbSession
from app.models.home import Home
from app.models.user import User
from app.schemas.home import ClosetResponse, ClosetWrite, HomeCreate, HomeResponse, HomeUpdate
from app.services.home_service import (
    ClosetNotFoundError,
    HomeLimitError,
    HomeNotFoundError,
    HomeService,
    InvalidTimezoneError,
    LastHomeError,
)
from app.utils.auth import get_current_user
from app.utils.errors import http_error

router = APIRouter(prefix="/homes", tags=["Homes"])

CurrentUser = Annotated[User, Depends(get_current_user)]


async def _response(service: HomeService, user: User) -> list[HomeResponse]:
    homes = await service.list_for(user.id)
    by_home, by_closet = await service.item_counts(user.id)

    def one(home: Home) -> HomeResponse:
        return HomeResponse(
            id=home.id,
            name=home.name,
            timezone=home.timezone,
            location_lat=home.location_lat,
            location_lon=home.location_lon,
            location_name=home.location_name,
            is_current=home.id == user.current_home_id,
            item_count=by_home.get(home.id, 0),
            closets=[
                ClosetResponse(id=c.id, name=c.name, item_count=by_closet.get(c.id, 0))
                for c in home.closets
            ],
            created_at=home.created_at,
        )

    return [one(home) for home in homes]


# Every change answers with the whole list, because one change can touch several homes: the item
# counts, which one is current.
@router.get("", response_model=list[HomeResponse])
async def list_homes(db: DbSession, current_user: CurrentUser) -> list[HomeResponse]:
    return await _response(HomeService(db), current_user)


@router.post("", response_model=list[HomeResponse], status_code=status.HTTP_201_CREATED)
async def create_home(
    data: HomeCreate, db: DbSession, current_user: CurrentUser
) -> list[HomeResponse]:
    service = HomeService(db)
    try:
        await service.create(current_user, data)
    except HomeLimitError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "HOME_LIMIT_REACHED") from None
    except InvalidTimezoneError as e:
        raise http_error(status.HTTP_422_UNPROCESSABLE_CONTENT, e, "INVALID_TIMEZONE") from None
    return await _response(service, current_user)


@router.patch("/{home_id}", response_model=list[HomeResponse])
async def update_home(
    home_id: UUID, data: HomeUpdate, db: DbSession, current_user: CurrentUser
) -> list[HomeResponse]:
    service = HomeService(db)
    try:
        await service.update(current_user, home_id, data)
    except HomeNotFoundError as e:
        raise http_error(status.HTTP_404_NOT_FOUND, e, "HOME_NOT_FOUND") from None
    except InvalidTimezoneError as e:
        raise http_error(status.HTTP_422_UNPROCESSABLE_CONTENT, e, "INVALID_TIMEZONE") from None
    return await _response(service, current_user)


@router.post("/{home_id}/select", response_model=list[HomeResponse])
async def select_home(
    home_id: UUID, db: DbSession, current_user: CurrentUser
) -> list[HomeResponse]:
    """Make this the current home, whose items and weather suggestions use."""
    service = HomeService(db)
    try:
        await service.select(current_user, home_id)
    except HomeNotFoundError as e:
        raise http_error(status.HTTP_404_NOT_FOUND, e, "HOME_NOT_FOUND") from None
    return await _response(service, current_user)


@router.delete("/{home_id}", response_model=list[HomeResponse])
async def delete_home(
    home_id: UUID,
    db: DbSession,
    current_user: CurrentUser,
    move_items_to: UUID | None = None,
) -> list[HomeResponse]:
    """Delete a home. Its items move to move_items_to, or to the current home."""
    service = HomeService(db)
    try:
        await service.delete(current_user, home_id, move_items_to)
    except HomeNotFoundError as e:
        raise http_error(status.HTTP_404_NOT_FOUND, e, "HOME_NOT_FOUND") from None
    except LastHomeError as e:
        raise http_error(status.HTTP_409_CONFLICT, e, "LAST_HOME") from None
    return await _response(service, current_user)


@router.post(
    "/{home_id}/closets", response_model=list[HomeResponse], status_code=status.HTTP_201_CREATED
)
async def create_closet(
    home_id: UUID, data: ClosetWrite, db: DbSession, current_user: CurrentUser
) -> list[HomeResponse]:
    service = HomeService(db)
    try:
        await service.add_closet(current_user.id, home_id, data.name)
    except HomeNotFoundError as e:
        raise http_error(status.HTTP_404_NOT_FOUND, e, "HOME_NOT_FOUND") from None
    except HomeLimitError as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "CLOSET_LIMIT_REACHED") from None
    return await _response(service, current_user)


@router.patch("/{home_id}/closets/{closet_id}", response_model=list[HomeResponse])
async def rename_closet(
    home_id: UUID,
    closet_id: UUID,
    data: ClosetWrite,
    db: DbSession,
    current_user: CurrentUser,
) -> list[HomeResponse]:
    service = HomeService(db)
    try:
        closet = await service.get_closet(current_user.id, home_id, closet_id)
    except ClosetNotFoundError as e:
        raise http_error(status.HTTP_404_NOT_FOUND, e, "CLOSET_NOT_FOUND") from None
    closet.name = data.name
    await db.flush()
    return await _response(service, current_user)


@router.delete("/{home_id}/closets/{closet_id}", response_model=list[HomeResponse])
async def delete_closet(
    home_id: UUID, closet_id: UUID, db: DbSession, current_user: CurrentUser
) -> list[HomeResponse]:
    """Delete a closet. Its items stay in the home."""
    service = HomeService(db)
    try:
        closet = await service.get_closet(current_user.id, home_id, closet_id)
    except ClosetNotFoundError as e:
        raise http_error(status.HTTP_404_NOT_FOUND, e, "CLOSET_NOT_FOUND") from None
    await db.delete(closet)
    await db.flush()
    return await _response(service, current_user)
