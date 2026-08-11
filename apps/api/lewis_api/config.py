from functools import lru_cache
from pathlib import Path
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _find_root_env(config_file: Path) -> Path | None:
    """The repo-root `.env`, for local development only. Containers get real
    environment variables and have no repo root — return None there rather
    than guessing at a path.

    Searches upward from `config_file` for a `.env`, stopping short of the
    filesystem root (`parents[:-1]`) so a stray `/.env` in a base image can
    never be silently loaded. Depending on a file's existence rather than a
    fixed ancestor depth means a future layout change degrades to "no env
    file" instead of crashing (too shallow) or loading the wrong one (too
    deep).
    """
    for parent in config_file.resolve().parents[:-1]:
        candidate = parent / ".env"
        if candidate.is_file():
            return candidate
    return None


_ROOT_ENV = _find_root_env(Path(__file__))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=_ROOT_ENV, extra="ignore")

    database_url: str = (
        "postgresql+asyncpg://lewis:lewis_local_dev@localhost:5432/lewis"
    )
    jwt_secret: str = "change-me-in-prod"
    jwt_expire_days: int = 7
    max_results: int = 7
    cookie_secure: bool = False
    # Empty is correct locally: the Vite proxy keeps the dev loop same-origin,
    # so no CORS is involved and nothing needs configuring.
    cors_origins: Annotated[list[str], NoDecode] = []
    anthropic_api_key: str = ""
    agent_model: str = "claude-haiku-4-5-20251001"
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"

    @field_validator("database_url")
    @classmethod
    def _require_async_driver(cls, value: str) -> str:
        """Railway hands out a bare `postgresql://`; some providers (Heroku-style)
        emit the legacy `postgres://` scheme instead. The async stack needs
        asyncpg either way, or `create_async_engine` crashes at import."""
        for scheme in ("postgresql://", "postgres://"):
            if value.startswith(scheme):
                return "postgresql+asyncpg://" + value[len(scheme) :]
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        """Accept `CORS_ORIGINS=https://a.com,https://b.com`.

        `NoDecode` on the field is what makes this reachable — otherwise
        pydantic-settings tries to JSON-parse the env value first and raises.
        """
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
