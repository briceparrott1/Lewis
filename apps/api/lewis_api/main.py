import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.memory import MemorySaver

from lewis_api.agent.graph import build_graph
from lewis_api.agent.llm import AnthropicLLM
from lewis_api.agent.tracing import init_langfuse, shutdown_langfuse
from lewis_api.auth.routes import router as auth_router
from lewis_api.chat.routes import router as chat_router
from lewis_api.config import Settings, get_settings
from lewis_api.db.base import async_session_maker
from lewis_api.jobs.routes import router as jobs_router
from lewis_api.profile.routes import router as profile_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    init_langfuse()

    # MemorySaver keeps this minimal for v1; swap for AsyncPostgresSaver to
    # persist clarify state across restarts (see docs/superpowers plan notes).
    app.state.agent_graph = build_graph(
        AnthropicLLM(), async_session_maker, MemorySaver()
    )
    yield
    shutdown_langfuse()


def _check_production_config(settings: Settings) -> None:
    """Catch a misconfigured deploy at startup, before uvicorn binds.

    `/api/health` must always return 200 once the process is up — checking
    there would let a bad deploy pass its health check and serve traffic
    anyway. `cookie_secure` is the production marker (only real deploys set
    it True), so misconfiguration there raises immediately instead of
    silently going live; the same conditions in development just warn.
    """
    problems = []
    if settings.jwt_secret == "change-me-in-prod":
        problems.append("JWT_SECRET is still the default value")
    if not settings.cors_origins:
        problems.append("CORS_ORIGINS is empty")

    for problem in problems:
        if settings.cookie_secure:
            raise RuntimeError(f"Refusing to start with COOKIE_SECURE=true: {problem}.")
        logger.warning("%s (allowed because COOKIE_SECURE is false)", problem)


def create_app() -> FastAPI:
    """Build the app from the current settings.

    A factory, not a module-level literal: a FastAPI app's middleware stack is
    fixed once built, so this is what lets tests vary CORS_ORIGINS.
    """
    settings = get_settings()
    _check_production_config(settings)

    app = FastAPI(title="Lewis API", lifespan=lifespan)

    origins = settings.cors_origins
    if origins:
        # An explicit allowlist, never a wildcard — a wildcard is invalid
        # alongside allow_credentials, and credentials are the whole point.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.include_router(auth_router)
    app.include_router(profile_router)
    app.include_router(jobs_router)
    app.include_router(chat_router)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
