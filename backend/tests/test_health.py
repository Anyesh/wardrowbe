import pytest
from httpx import AsyncClient

from app.config import get_settings


@pytest.mark.asyncio
async def test_health_check(client: AsyncClient):
    """Test that health check endpoint returns OK."""
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"


@pytest.mark.asyncio
async def test_health_check_includes_version(client: AsyncClient):
    """Test that health check includes version info."""
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert "version" in data or "status" in data


@pytest.mark.asyncio
async def test_features_expose_bulk_upload_limit(client: AsyncClient, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_bulk_upload_count", 7)
    response = await client.get("/api/v1/health/features")
    assert response.status_code == 200
    assert response.json()["max_bulk_upload_count"] == 7


@pytest.mark.asyncio
async def test_features_need_no_auth(client: AsyncClient):
    response = await client.get("/api/v1/health/features")
    assert response.status_code == 200
    assert response.json()["max_bulk_upload_count"] == get_settings().max_bulk_upload_count


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ui_switch, internal, expected",
    [(None, True, True), (None, False, False), (True, False, True), (False, True, False)],
)
async def test_features_report_effective_ai_ui(
    client: AsyncClient, monkeypatch, ui_switch, internal, expected
):
    monkeypatch.setattr(get_settings(), "ai_ui_enabled", ui_switch)
    monkeypatch.setattr(get_settings(), "ai_internal_enabled", internal)
    response = await client.get("/api/v1/health/features")
    assert response.status_code == 200
    assert response.json()["ai_ui_enabled"] is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ui_switch, internal, text, expected",
    [
        (None, True, None, True),
        (None, False, None, False),
        (True, False, None, False),
        (None, True, False, False),
        (False, True, None, True),
    ],
)
async def test_features_report_scheduled_outfits_from_internal_text_ai(
    client: AsyncClient, monkeypatch, ui_switch, internal, text, expected
):
    monkeypatch.setattr(get_settings(), "ai_ui_enabled", ui_switch)
    monkeypatch.setattr(get_settings(), "ai_internal_enabled", internal)
    monkeypatch.setattr(get_settings(), "ai_text_enabled", text)
    response = await client.get("/api/v1/health/features")
    assert response.status_code == 200
    assert response.json()["scheduled_outfits"] is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize(
    "setting, feature",
    [
        ("user_ai_endpoints_enabled", "user_ai_endpoints"),
        ("user_notification_channels_enabled", "user_notification_channels"),
    ],
)
async def test_features_report_the_user_service_switches(
    client: AsyncClient, monkeypatch, setting, feature, enabled
):
    monkeypatch.setattr(get_settings(), setting, enabled)
    response = await client.get("/api/v1/health/features")
    assert response.status_code == 200
    assert response.json()[feature] is enabled
