import pytest

from lewis_api.config import get_settings
from lewis_api.main import create_app

REAL_SECRET = "a-real-production-secret"
REAL_ORIGINS = "https://app.example.com"


@pytest.fixture(autouse=True)
def _clear_settings_cache():
    """Settings are cached via @lru_cache; each test sets its own env, so the
    cache must be cleared before and after every test in this module."""
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_default_jwt_secret_in_production_raises(monkeypatch):
    # Explicit, not delenv: a developer's local .env may already override the
    # class default with a real secret, which would mask what this tests.
    monkeypatch.setenv("JWT_SECRET", "change-me-in-prod")
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("CORS_ORIGINS", REAL_ORIGINS)
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="JWT_SECRET is still the default value"):
        create_app()


def test_empty_cors_origins_in_production_raises(monkeypatch):
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("JWT_SECRET", REAL_SECRET)
    monkeypatch.setenv("CORS_ORIGINS", "")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="CORS_ORIGINS is empty"):
        create_app()


def test_fully_configured_production_settings_do_not_raise(monkeypatch):
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("JWT_SECRET", REAL_SECRET)
    monkeypatch.setenv("CORS_ORIGINS", REAL_ORIGINS)
    get_settings.cache_clear()
    create_app()


def test_development_defaults_only_warn_and_do_not_raise(monkeypatch, caplog):
    """cookie_secure defaults to False (dev/test) — the same misconfiguration
    that would raise in production must only log warnings here."""
    monkeypatch.delenv("COOKIE_SECURE", raising=False)
    # Explicit, not delenv: a developer's local .env may already override the
    # class default with a real secret, which would mask what this tests.
    monkeypatch.setenv("JWT_SECRET", "change-me-in-prod")
    monkeypatch.setenv("CORS_ORIGINS", "")
    get_settings.cache_clear()
    with caplog.at_level("WARNING"):
        create_app()
    assert "JWT_SECRET is still the default value" in caplog.text
    assert "CORS_ORIGINS is empty" in caplog.text
