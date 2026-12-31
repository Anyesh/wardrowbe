from typing import Annotated
from urllib.parse import urlparse
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, status

from app.config import get_settings
from app.database import DbSession
from app.models.user import User
from app.schemas.outfit import stored_occasion_or_default
from app.schemas.preference import PreferenceResponse, PreferenceUpdate, StyleProfile
from app.services.preference_service import PreferenceService
from app.utils.ai_endpoints import endpoint_api_key, find_stored_endpoint, public_endpoint
from app.utils.auth import get_current_user
from app.utils.errors import CodedHTTPException
from app.utils.preference_defaults import (
    DEFAULT_LAYERING_PREFERENCE,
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

router = APIRouter(prefix="/users/me/preferences", tags=["Preferences"])


def _build_preference_response(preferences) -> PreferenceResponse:
    return PreferenceResponse(
        color_favorites=preferences.color_favorites
        if preferences.color_favorites is not None
        else [],
        color_avoid=preferences.color_avoid if preferences.color_avoid is not None else [],
        style_profile=preferences.style_profile
        if preferences.style_profile is not None
        else StyleProfile().model_dump(),
        default_occasion=stored_occasion_or_default(preferences.default_occasion),
        temperature_unit=preferences.temperature_unit
        if preferences.temperature_unit is not None
        else DEFAULT_TEMPERATURE_UNIT,
        temperature_sensitivity=preferences.temperature_sensitivity
        if preferences.temperature_sensitivity is not None
        else DEFAULT_TEMPERATURE_SENSITIVITY,
        cold_threshold=preferences.cold_threshold
        if preferences.cold_threshold is not None
        else DEFAULT_COLD_THRESHOLD,
        hot_threshold=preferences.hot_threshold
        if preferences.hot_threshold is not None
        else DEFAULT_HOT_THRESHOLD,
        layering_preference=preferences.layering_preference
        if preferences.layering_preference is not None
        else DEFAULT_LAYERING_PREFERENCE,
        currency=preferences.currency,
        avoid_repeat_days=preferences.avoid_repeat_days
        if preferences.avoid_repeat_days is not None
        else DEFAULT_AVOID_REPEAT_DAYS,
        prefer_underused_items=preferences.prefer_underused_items
        if preferences.prefer_underused_items is not None
        else DEFAULT_PREFER_UNDERUSED_ITEMS,
        variety_level=preferences.variety_level
        if preferences.variety_level is not None
        else DEFAULT_VARIETY_LEVEL,
        ai_endpoints=[
            public_endpoint(ep) for ep in (preferences.ai_endpoints or []) if isinstance(ep, dict)
        ],
        excluded_item_ids=preferences.excluded_item_ids
        if preferences.excluded_item_ids is not None
        else [],
    )


@router.get("", response_model=PreferenceResponse)
async def get_preferences(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> PreferenceResponse:
    service = PreferenceService(db)
    preferences = await service.get_or_create_preferences(current_user.id)
    return _build_preference_response(preferences)


def _require_user_ai_endpoints() -> None:
    if not get_settings().user_ai_endpoints_enabled:
        raise CodedHTTPException(
            status.HTTP_403_FORBIDDEN,
            "USER_AI_ENDPOINTS_DISABLED",
            "Personal AI endpoints are turned off on this server",
        )


@router.patch("", response_model=PreferenceResponse)
async def update_preferences(
    data: PreferenceUpdate,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> PreferenceResponse:
    if "ai_endpoints" in data.model_fields_set:
        _require_user_ai_endpoints()
    service = PreferenceService(db)
    preferences = await service.update_preferences(current_user.id, data)
    return _build_preference_response(preferences)


@router.post("/reset", response_model=PreferenceResponse)
async def reset_preferences(
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> PreferenceResponse:
    service = PreferenceService(db)
    preferences = await service.reset_preferences(current_user.id)
    return _build_preference_response(preferences)


@router.post("/excluded-items/{item_id}", response_model=dict)
async def add_excluded_item(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    service = PreferenceService(db)
    preferences = await service.add_excluded_item(current_user.id, item_id)
    return {"excluded_item_ids": [str(i) for i in preferences.excluded_item_ids]}


@router.delete("/excluded-items/{item_id}", response_model=dict)
async def remove_excluded_item(
    item_id: UUID,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    service = PreferenceService(db)
    preferences = await service.remove_excluded_item(current_user.id, item_id)
    return {"excluded_item_ids": [str(i) for i in preferences.excluded_item_ids]}


# Names that mark a model as able to read images, for sorting a server's model list in Settings.
VISION_MODEL_HINTS = ("moondream", "llava", "bakllava", "vision", "-vl", "pixtral")


def _sorted_models(model_names: list[str]) -> dict:
    vision_models = [m for m in model_names if any(v in m.lower() for v in VISION_MODEL_HINTS)]
    return {
        "status": "connected",
        "available_models": model_names,
        "vision_models": vision_models,
        "text_models": [m for m in model_names if m not in vision_models],
    }


KEY_REJECTED_STATUSES = (401, 403)


def _key_rejected(status_code: int) -> dict:
    return {
        "status": "error",
        "error": f"HTTP {status_code} - check the API key",
        "error_code": "AI_ENDPOINT_KEY_REJECTED",
        "params": {"status": status_code},
    }


@router.post("/test-ai-endpoint", response_model=dict)
async def test_ai_endpoint(
    data: dict,
    db: DbSession,
    current_user: Annotated[User, Depends(get_current_user)],
) -> dict:
    _require_user_ai_endpoints()
    url = str(data.get("url") or "").rstrip("/")
    if not url:
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "URL_REQUIRED",
            "URL is required",
        )

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise CodedHTTPException(
            status.HTTP_400_BAD_REQUEST,
            "URL_SCHEME_UNSUPPORTED",
            "Only HTTP and HTTPS URLs are allowed",
        )

    # A key typed into the form is tested as is, and an empty one (the saved key was removed in the
    # form) tests without a key. Otherwise the saved endpoint's key is used, but only while the form
    # still points at the URL that key was saved for.
    typed_key = data.get("api_key")
    api_key = (str(typed_key).strip() or None) if typed_key is not None else None
    if typed_key is None:
        preferences = await PreferenceService(db).get_or_create_preferences(current_user.id)
        stored = find_stored_endpoint(
            preferences.ai_endpoints, endpoint_id=data.get("id") or None, url=url
        )
        if stored is not None:
            api_key = endpoint_api_key(stored, get_settings().ai_api_key)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            # OpenAI-compatible servers (vLLM, LM Studio, OpenAI, recent Ollama) list models here.
            response = await client.get(f"{url}/models", headers=headers)
            if response.status_code in KEY_REJECTED_STATUSES:
                return _key_rejected(response.status_code)
            if response.status_code == 200:
                try:
                    models = response.json().get("data")
                except ValueError:
                    models = None
                if isinstance(models, list):
                    return _sorted_models([m.get("id", "") for m in models if isinstance(m, dict)])

            # Older Ollama only lists its models on its own API.
            response = await client.get(url.replace("/v1", "/api/tags"), headers=headers)
            if response.status_code == 200:
                models = response.json().get("models", [])
                return _sorted_models([m.get("name", "") for m in models if isinstance(m, dict)])
            if response.status_code in KEY_REJECTED_STATUSES:
                return _key_rejected(response.status_code)
            return {
                "status": "error",
                "error": f"HTTP {response.status_code}",
                "error_code": "AI_ENDPOINT_HTTP_ERROR",
                "params": {"status": response.status_code},
            }
    except httpx.ConnectError:
        return {
            "status": "error",
            "error": "Connection refused - is the server running?",
            "error_code": "AI_ENDPOINT_REFUSED",
        }
    except httpx.TimeoutException:
        return {
            "status": "error",
            "error": "Connection timed out",
            "error_code": "AI_ENDPOINT_TIMEOUT",
        }
    except Exception as e:
        return {
            "status": "error",
            "error": str(e),
            "error_code": "AI_ENDPOINT_FAILED",
        }
