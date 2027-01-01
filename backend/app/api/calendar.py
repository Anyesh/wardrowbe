import logging
from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.database import DbSession
from app.models.user import User
from app.schemas.calendar import CalendarConnectRequest, CalendarEventResponse, CalendarResponse
from app.services.calendar_service import CalendarError, CalendarEvent, CalendarService
from app.utils.auth import get_current_user
from app.utils.errors import http_error
from app.utils.rate_limit import rate_limit_by_user
from app.utils.safe_fetch import FetchError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/calendar", tags=["Calendar"])

CurrentUser = Annotated[User, Depends(get_current_user)]


def _connected(events: list[CalendarEvent]) -> CalendarResponse:
    return CalendarResponse(
        status="connected", events=[CalendarEventResponse.model_validate(e) for e in events]
    )


@router.get("", response_model=CalendarResponse)
async def get_calendar(db: DbSession, current_user: CurrentUser) -> CalendarResponse:
    """The events of today and tomorrow. A calendar that cannot be read is not an error here."""
    service = CalendarService(db)
    if not await service.is_connected(current_user):
        return CalendarResponse(status="not_connected")
    try:
        return _connected(await service.upcoming_events(current_user))
    except CalendarError as e:
        logger.info("Calendar of user %s is unavailable: %s", current_user.id, e.code)
        return CalendarResponse(status="unavailable")


@router.post("", response_model=CalendarResponse)
async def connect_calendar(
    request: CalendarConnectRequest, db: DbSession, current_user: CurrentUser
) -> CalendarResponse:
    await rate_limit_by_user(current_user.id, "calendar", max_requests=10, window_seconds=60)
    try:
        events = await CalendarService(db).connect(current_user, request.url.get_secret_value())
    except (CalendarError, FetchError) as e:
        raise http_error(status.HTTP_400_BAD_REQUEST, e, "CALENDAR_UNAVAILABLE") from None
    return _connected(events)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_calendar(db: DbSession, current_user: CurrentUser) -> None:
    await CalendarService(db).disconnect(current_user)
