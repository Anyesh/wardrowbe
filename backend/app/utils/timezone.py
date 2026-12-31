import logging
from datetime import UTC, date, datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.models import User
from app.models.outfit import TimeOfDay
from app.utils.errors import Coded

logger = logging.getLogger(__name__)


def _load_zone(name: str | None) -> ZoneInfo | None:
    if not name:
        return None
    try:
        return ZoneInfo(name)
    # With the tzdata package installed, Python 3.11 lets a key naming one of its
    # directories ("America") escape as IsADirectoryError instead of not-found.
    except (ZoneInfoNotFoundError, ValueError, IsADirectoryError):
        return None


def is_valid_timezone(name: str | None) -> bool:
    return _load_zone(name) is not None


# Cached so that a bad stored zone warns once per process instead of on every
# minute's schedule check.
@lru_cache(maxsize=256)
def resolve_timezone(name: str | None) -> ZoneInfo:
    zone = _load_zone(name)
    if zone is not None:
        return zone
    if name:
        logger.warning("Unknown timezone %r, using UTC", name)
    return ZoneInfo("UTC")


def get_user_timezone(user: User) -> ZoneInfo:
    return resolve_timezone(user.timezone)


def get_user_now(user: User) -> datetime:
    return datetime.now(UTC).astimezone(get_user_timezone(user))


def get_user_today(user: User) -> date:
    return get_user_now(user).date()


def time_of_day_at(hour: int) -> TimeOfDay:
    if 6 <= hour < 12:
        return TimeOfDay.morning
    elif 12 <= hour < 17:
        return TimeOfDay.afternoon
    elif 17 <= hour < 21:
        return TimeOfDay.evening
    else:
        return TimeOfDay.night


class WornDateInFutureError(Coded, ValueError):
    code = "WORN_DATE_IN_FUTURE"


class WashDateInFutureError(Coded, ValueError):
    code = "WASH_DATE_IN_FUTURE"


def _resolve_date_up_to_today(user: User, requested: date | None, error: Exception) -> date:
    today = get_user_today(user)
    if requested is None:
        return today
    if requested > today:
        raise error
    return requested


def resolve_worn_date(user: User, requested: date | None) -> date:
    return _resolve_date_up_to_today(
        user, requested, WornDateInFutureError("A wear cannot be dated after today")
    )


def resolve_wash_date(user: User, requested: date | None) -> date:
    return _resolve_date_up_to_today(
        user, requested, WashDateInFutureError("A wash cannot be dated after today")
    )
