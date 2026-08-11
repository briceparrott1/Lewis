from pathlib import Path

from lewis_api.config import Settings, _find_root_env, get_settings

_ENV_EXAMPLE = Path(__file__).resolve().parents[3] / ".env.example"


def test_bare_postgres_scheme_gains_the_asyncpg_driver():
    settings = Settings(database_url="postgresql://u:p@host:5432/lewis")
    assert settings.database_url == "postgresql+asyncpg://u:p@host:5432/lewis"


def test_an_already_prefixed_url_is_left_alone():
    url = "postgresql+asyncpg://u:p@host:5432/lewis"
    assert Settings(database_url=url).database_url == url


def test_legacy_postgres_scheme_gains_the_asyncpg_driver():
    """Heroku-style URLs use the legacy `postgres://` scheme; some providers
    still emit it. Left unnormalized, `create_async_engine` crashes at import
    with `NoSuchModuleError` — the exact class of crash-loop this exists to
    prevent."""
    settings = Settings(database_url="postgres://u:p@host:5432/lewis")
    assert settings.database_url == "postgresql+asyncpg://u:p@host:5432/lewis"


def test_cors_origins_default_to_empty_for_local_development():
    # Read the class default, not an instance: an instance would pick up the
    # developer's own .env and make this test machine-dependent.
    assert Settings.model_fields["cors_origins"].default == []


def test_cors_origins_parse_from_a_comma_separated_env_value(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "https://a.example.com, https://b.example.com")
    get_settings.cache_clear()
    try:
        assert get_settings().cors_origins == [
            "https://a.example.com",
            "https://b.example.com",
        ]
    finally:
        get_settings.cache_clear()


def test_env_example_agrees_with_the_code_default_for_max_results():
    """`.env.example` doubles as the deployment checklist — Railway and Vercel
    prefill their variable editors from it — so a silent disagreement here
    means local and production behave differently."""
    line = next(
        line
        for line in _ENV_EXAMPLE.read_text().splitlines()
        if line.startswith("MAX_RESULTS=")
    )
    assert int(line.split("=", 1)[1]) == Settings.model_fields["max_results"].default


def test_env_example_does_not_advertise_test_only_variables():
    """TEST_DATABASE_URL belongs to the test harness, not to an app env
    template that a deploy platform will import verbatim."""
    assert "TEST_DATABASE_URL" not in _ENV_EXAMPLE.read_text()


def test_shallow_container_layout_resolves_to_no_env_file(monkeypatch):
    """Regression test for the original `IndexError: 3`: a container-shallow
    source tree (`/app/lewis_api/config.py`, three ancestors) must degrade to
    'no env file', not crash and not guess at a path."""
    monkeypatch.setattr(Path, "is_file", lambda self: False)
    assert _find_root_env(Path("/app/lewis_api/config.py")) is None


def test_env_file_in_an_ancestor_directory_is_found(tmp_path):
    root_env = tmp_path / ".env"
    root_env.write_text("")
    fake_config_file = tmp_path / "lewis_api" / "config.py"
    assert _find_root_env(fake_config_file) == root_env


def test_env_file_at_the_filesystem_root_is_never_returned(tmp_path, monkeypatch):
    """The upward search must stop short of `/` (`parents[:-1]`): a stray
    `/.env` baked into a base image must never be silently loaded, even if
    one exists. Simulated via monkeypatch rather than writing to the real
    filesystem root."""

    def fake_is_file(self: Path) -> bool:
        return self == Path("/.env")

    monkeypatch.setattr(Path, "is_file", fake_is_file)
    fake_config_file = tmp_path / "lewis_api" / "config.py"
    assert _find_root_env(fake_config_file) is None
