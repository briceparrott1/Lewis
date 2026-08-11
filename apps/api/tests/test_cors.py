import httpx
import pytest
from httpx import ASGITransport

from lewis_api.config import get_settings
from lewis_api.main import create_app

ALLOWED = "https://app.example.com"


@pytest.fixture
async def cors_client(monkeypatch):
    """An app built with exactly one allowed origin.

    `create_app` reads settings once, so the environment has to be set before
    the app is built — hence a fresh app per test rather than the shared one.
    """
    monkeypatch.setenv("CORS_ORIGINS", ALLOWED)
    get_settings.cache_clear()
    transport = ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    get_settings.cache_clear()


async def test_preflight_from_the_allowed_origin_is_accepted(cors_client):
    resp = await cors_client.options(
        "/api/auth/login",
        headers={
            "Origin": ALLOWED,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == ALLOWED
    # Without this the browser drops the session cookie on every API call.
    assert resp.headers["access-control-allow-credentials"] == "true"


async def test_preflight_from_any_other_origin_is_rejected(cors_client):
    resp = await cors_client.options(
        "/api/auth/login",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert resp.status_code == 400
    # The absent header is the part the browser actually enforces.
    assert "access-control-allow-origin" not in resp.headers


async def test_no_cors_headers_when_cors_origins_is_unset(monkeypatch):
    """Local development is same-origin through the Vite proxy — the middleware
    should not be installed at all."""
    monkeypatch.setenv("CORS_ORIGINS", "")
    get_settings.cache_clear()
    transport = ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        resp = await c.get("/api/health", headers={"Origin": ALLOWED})
    get_settings.cache_clear()
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers
