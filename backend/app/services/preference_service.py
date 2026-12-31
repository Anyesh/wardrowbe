import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.config import get_settings
from app.models.preference import UserPreference
from app.schemas.preference import PreferenceUpdate, StyleProfile
from app.utils.ai_endpoints import merge_endpoints
from app.utils.preference_defaults import (
    DEFAULT_LAYERING_PREFERENCE,
    DEFAULT_OCCASION,
    DEFAULT_PREFER_UNDERUSED_ITEMS,
    DEFAULT_TEMPERATURE_SENSITIVITY,
    DEFAULT_TEMPERATURE_UNIT,
    DEFAULT_VARIETY_LEVEL,
)
from app.utils.scales import (
    DEFAULT_AVOID_REPEAT_DAYS,
    DEFAULT_COLD_THRESHOLD,
    DEFAULT_HOT_THRESHOLD,
)


class PreferenceService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def get_preferences(self, user_id: uuid.UUID) -> UserPreference | None:
        result = await self.db.execute(
            select(UserPreference).where(UserPreference.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def get_or_create_preferences(self, user_id: uuid.UUID) -> UserPreference:
        preferences = await self.get_preferences(user_id)
        if preferences:
            return preferences
        return await self._create_default_preferences(user_id)

    async def _create_default_preferences(
        self, user_id: uuid.UUID, ai_endpoints: list[dict] | None = None
    ) -> UserPreference:
        preferences = UserPreference(
            user_id=user_id,
            color_favorites=[],
            color_avoid=[],
            style_profile=StyleProfile().model_dump(),
            default_occasion=DEFAULT_OCCASION,
            temperature_unit=DEFAULT_TEMPERATURE_UNIT,
            temperature_sensitivity=DEFAULT_TEMPERATURE_SENSITIVITY,
            cold_threshold=DEFAULT_COLD_THRESHOLD,
            hot_threshold=DEFAULT_HOT_THRESHOLD,
            layering_preference=DEFAULT_LAYERING_PREFERENCE,
            avoid_repeat_days=DEFAULT_AVOID_REPEAT_DAYS,
            prefer_underused_items=DEFAULT_PREFER_UNDERUSED_ITEMS,
            variety_level=DEFAULT_VARIETY_LEVEL,
            excluded_item_ids=[],
            excluded_combinations=[],
            ai_endpoints=ai_endpoints or [],
        )
        self.db.add(preferences)
        await self.db.commit()
        await self.db.refresh(preferences)
        return preferences

    async def update_preferences(
        self, user_id: uuid.UUID, data: PreferenceUpdate
    ) -> UserPreference:
        preferences = await self.get_or_create_preferences(user_id)

        update_data = data.model_dump(exclude_unset=True)
        update_data = self._strip_color_overlaps(update_data, preferences)

        for field, value in update_data.items():
            if field == "style_profile" and value is not None:
                current_profile = dict(preferences.style_profile or {})
                update_value = value.model_dump() if hasattr(value, "model_dump") else value
                current_profile.update(update_value)
                preferences.style_profile = current_profile
                flag_modified(preferences, "style_profile")
            elif field == "ai_endpoints" and value is not None:
                # Keys are write-only, so an endpoint sent back without one keeps the stored key.
                preferences.ai_endpoints = merge_endpoints(
                    data.ai_endpoints, preferences.ai_endpoints
                )
                flag_modified(preferences, "ai_endpoints")
            elif field in (
                "color_favorites",
                "color_avoid",
                "excluded_item_ids",
                "excluded_combinations",
            ):
                setattr(preferences, field, value)
                flag_modified(preferences, field)
            else:
                setattr(preferences, field, value)

        await self.db.commit()
        await self.db.refresh(preferences)
        return preferences

    @staticmethod
    def _strip_color_overlaps(update_data: dict, preferences: UserPreference) -> dict:
        has_favorites = "color_favorites" in update_data
        has_avoid = "color_avoid" in update_data

        if has_favorites and has_avoid:
            overlap = set(update_data["color_favorites"]) & set(update_data["color_avoid"])
            if overlap:
                update_data["color_avoid"] = [
                    c for c in update_data["color_avoid"] if c not in overlap
                ]
        elif has_favorites:
            new_favorites = set(update_data["color_favorites"])
            saved_avoid = list(preferences.color_avoid or [])
            stripped = [c for c in saved_avoid if c not in new_favorites]
            if stripped != saved_avoid:
                update_data["color_avoid"] = stripped
        elif has_avoid:
            new_avoid = set(update_data["color_avoid"])
            saved_favorites = list(preferences.color_favorites or [])
            stripped = [c for c in saved_favorites if c not in new_avoid]
            if stripped != saved_favorites:
                update_data["color_favorites"] = stripped

        return update_data

    async def reset_preferences(self, user_id: uuid.UUID) -> UserPreference:
        preferences = await self.get_preferences(user_id)
        hidden_endpoints = None
        if preferences:
            # Settings hides the endpoints while they are switched off, and their keys cannot be
            # read back, so a reset must not delete what the user cannot see.
            if not get_settings().user_ai_endpoints_enabled:
                hidden_endpoints = preferences.ai_endpoints
            await self.db.delete(preferences)
            await self.db.flush()

        return await self._create_default_preferences(user_id, ai_endpoints=hidden_endpoints)

    async def add_excluded_item(self, user_id: uuid.UUID, item_id: uuid.UUID) -> UserPreference:
        preferences = await self.get_or_create_preferences(user_id)
        # A row created before the column had a default can hold NULL instead of an empty list.
        current = preferences.excluded_item_ids or []
        if item_id not in current:
            preferences.excluded_item_ids = [*current, item_id]
            flag_modified(preferences, "excluded_item_ids")
            await self.db.commit()
            await self.db.refresh(preferences)
        return preferences

    async def remove_excluded_item(self, user_id: uuid.UUID, item_id: uuid.UUID) -> UserPreference:
        preferences = await self.get_or_create_preferences(user_id)
        current = preferences.excluded_item_ids or []
        if preferences.excluded_item_ids is None:
            preferences.excluded_item_ids = []
        if item_id in current:
            preferences.excluded_item_ids = [i for i in current if i != item_id]
            flag_modified(preferences, "excluded_item_ids")
            await self.db.commit()
            await self.db.refresh(preferences)
        return preferences
