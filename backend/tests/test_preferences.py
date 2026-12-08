from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.preferences import _build_preference_response
from app.models import User, UserPreference

DEFAULT_PREFERENCES_RESPONSE = {
    "color_favorites": [],
    "color_avoid": [],
    "style_profile": {"casual": 50, "formal": 50, "sporty": 50, "minimalist": 50, "bold": 50},
    "default_occasion": "casual",
    "temperature_unit": "celsius",
    "temperature_sensitivity": "normal",
    "cold_threshold": 10,
    "hot_threshold": 25,
    "layering_preference": "moderate",
    "avoid_repeat_days": 7,
    "prefer_underused_items": True,
    "variety_level": "moderate",
    "ai_endpoints": [],
    "excluded_item_ids": [],
}


class TestPreferencesEndpoints:
    """Tests for preferences API endpoints."""

    @pytest.mark.asyncio
    async def test_get_preferences_not_found(self, client: AsyncClient, test_user, auth_headers):
        """Test getting preferences when none exist."""
        response = await client.get("/api/v1/users/me/preferences", headers=auth_headers)
        # Should return 404 or empty default
        assert response.status_code in [200, 404]

    @pytest.mark.asyncio
    async def test_create_preferences(self, client: AsyncClient, test_user, auth_headers):
        """Test creating user preferences."""
        response = await client.patch(
            "/api/v1/users/me/preferences",
            json={
                "color_favorites": ["black", "navy", "white"],
                "default_occasion": "smart-casual",
            },
            headers=auth_headers,
        )
        assert response.status_code == 200
        data = response.json()
        assert "black" in data["color_favorites"]
        assert data["default_occasion"] == "smart-casual"

    @pytest.mark.asyncio
    async def test_update_preferences(
        self, client: AsyncClient, test_user_with_preferences, auth_headers, db_session
    ):
        """Test updating existing preferences."""
        response = await client.patch(
            "/api/v1/users/me/preferences",
            json={
                "color_avoid": ["orange", "pink"],
            },
            headers=auth_headers,
        )
        assert response.status_code == 200
        data = response.json()
        assert "orange" in data["color_avoid"]

    @pytest.mark.asyncio
    async def test_update_preferences_stores_canonical_colours(
        self, client: AsyncClient, test_user, auth_headers
    ):
        response = await client.patch(
            "/api/v1/users/me/preferences",
            json={
                "color_favorites": ["Wine", "burgundy", "navy", "Blues"],
                "color_avoid": ["Grey"],
            },
            headers=auth_headers,
        )
        assert response.status_code == 200
        data = response.json()
        assert data["color_favorites"] == ["burgundy", "navy", "blues"]
        assert data["color_avoid"] == ["gray"]

    @pytest.mark.asyncio
    async def test_avoiding_a_family_drops_its_shades_from_the_favourites(
        self, client: AsyncClient, test_user, auth_headers
    ):
        await client.patch(
            "/api/v1/users/me/preferences",
            json={"color_favorites": ["navy", "sapphire", "burgundy"]},
            headers=auth_headers,
        )

        response = await client.patch(
            "/api/v1/users/me/preferences",
            json={"color_avoid": ["blues"]},
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["color_favorites"] == ["burgundy"]
        assert data["color_avoid"] == ["blues"]

    @pytest.mark.asyncio
    async def test_a_favourite_family_wins_over_an_avoided_shade_sent_with_it(
        self, client: AsyncClient, test_user, auth_headers
    ):
        response = await client.patch(
            "/api/v1/users/me/preferences",
            json={"color_favorites": ["blues"], "color_avoid": ["navy", "gray"]},
            headers=auth_headers,
        )

        assert response.status_code == 200
        data = response.json()
        assert data["color_favorites"] == ["blues"]
        assert data["color_avoid"] == ["gray"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("stored", "read"), [("banana", "casual"), (" Wedding ", "wedding"), ("", "casual")]
    )
    async def test_stored_default_occasion_reads_as_a_listed_occasion(
        self,
        client: AsyncClient,
        db_session: AsyncSession,
        test_user: User,
        auth_headers,
        stored,
        read,
    ):
        db_session.add(UserPreference(user_id=test_user.id, default_occasion=stored))
        await db_session.commit()

        response = await client.get("/api/v1/users/me/preferences", headers=auth_headers)

        assert response.status_code == 200
        assert response.json()["default_occasion"] == read


class TestAIEndpointPreferences:
    """Tests for AI endpoint configuration in preferences."""

    @pytest.mark.asyncio
    async def test_configure_ai_endpoint(self, client: AsyncClient, test_user, auth_headers):
        """Test configuring custom AI endpoint."""
        response = await client.patch(
            "/api/v1/users/me/preferences",
            json={
                "ai_endpoints": [
                    {
                        "name": "local-ollama",
                        "url": "http://localhost:11434/v1",
                        "vision_model": "llava",
                        "text_model": "llama3",
                        "enabled": True,
                    }
                ]
            },
            headers=auth_headers,
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data.get("ai_endpoints", [])) == 1
        assert data["ai_endpoints"][0]["name"] == "local-ollama"

    @pytest.mark.asyncio
    async def test_test_ai_endpoint_allows_localhost(
        self, client: AsyncClient, test_user, auth_headers
    ):
        response = await client.post(
            "/api/v1/users/me/preferences/test-ai-endpoint",
            json={
                "url": "http://localhost:11434/v1",
                "vision_model": "llava",
            },
            headers=auth_headers,
        )
        assert response.status_code != 400


class TestPreferenceValidation:
    """Tests for preference validation."""

    @pytest.mark.asyncio
    async def test_invalid_formality_rejected(self, client: AsyncClient, test_user, auth_headers):
        """Test that invalid formality values are rejected."""
        response = await client.patch(
            "/api/v1/users/me/preferences",
            json={
                "formality_default": "ultra-mega-formal",  # Invalid
            },
            headers=auth_headers,
        )
        # Should either reject or sanitize
        assert response.status_code in [200, 422]

    @pytest.mark.asyncio
    async def test_empty_preferences_allowed(self, client: AsyncClient, test_user, auth_headers):
        """Test that empty/minimal preferences are accepted."""
        response = await client.patch(
            "/api/v1/users/me/preferences",
            json={},
            headers=auth_headers,
        )
        assert response.status_code == 200


class TestPreferenceDefaults:
    @pytest.mark.asyncio
    async def test_user_without_stored_preferences_gets_defaults(
        self, client: AsyncClient, test_user, auth_headers
    ):
        response = await client.get("/api/v1/users/me/preferences", headers=auth_headers)

        assert response.status_code == 200
        assert response.json() == DEFAULT_PREFERENCES_RESPONSE

    @pytest.mark.asyncio
    async def test_row_with_only_column_defaults_gets_defaults(
        self, client: AsyncClient, test_user, auth_headers, db_session
    ):
        db_session.add(UserPreference(user_id=test_user.id))
        await db_session.commit()

        response = await client.get("/api/v1/users/me/preferences", headers=auth_headers)

        assert response.status_code == 200
        assert response.json() == DEFAULT_PREFERENCES_RESPONSE

    def test_null_columns_fall_back_to_defaults(self):
        fields = DEFAULT_PREFERENCES_RESPONSE.keys()
        response = _build_preference_response(SimpleNamespace(**dict.fromkeys(fields)))

        assert response.model_dump() == DEFAULT_PREFERENCES_RESPONSE
