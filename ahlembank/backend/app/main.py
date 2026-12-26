"""AhlemBank Backend — FastAPI application initialization (Phase 4.1).

Modular monolith entrypoint configuring:
- Environment-driven settings (Pydantic Settings)
- Application logging
- CORS from environment variables
- OpenAPI / Swagger / ReDoc (enabled in development environments only)
- Centralized exception handling
- Root health checks (/health, /health/db)
- Versioned API router (/api/v1)
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.agents.checkpoints import (
    start_agent_checkpointer,
    stop_agent_checkpointer,
)
from app.api.error_handlers import register_exception_handlers
from app.api.router import api_router
from app.api.routes.health import router as health_router
from app.core.config import get_settings
from app.core.constants import OPENAPI_TAGS
from app.core.database import reset_engine
from app.core.logging import configure_logging

# Register every SQLAlchemy model before the app serves requests. String
# relationships (e.g. Customer.conversations -> "Conversation") can only be
# resolved by the mapper if app.memory.short_term.models has been imported —
# without this, the first ORM query (e.g. /auth/login) fails with
# InvalidRequestError: failed to locate a name.
import app.core.model_registry  # noqa: F401,E402


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Manage application startup and shutdown resources."""
    # One shared agent checkpointer for the whole process: saver.setup()
    # (DDL) runs once here instead of on every chat message, and the pool
    # stays open until shutdown. One-shot contexts (tests/scripts) keep
    # using open_agent_checkpointer() per invocation.
    await start_agent_checkpointer()
    try:
        yield
    finally:
        await stop_agent_checkpointer()
        reset_engine()


def create_app() -> FastAPI:
    """Create and configure the AhlemBank FastAPI application."""
    settings = get_settings()
    configure_logging(settings.LOG_LEVEL)

    docs_url = "/docs" if settings.is_development else None
    redoc_url = "/redoc" if settings.is_development else None
    openapi_url = "/openapi.json" if settings.is_development else None

    application = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        debug=settings.APP_DEBUG,
        openapi_tags=OPENAPI_TAGS,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
        lifespan=lifespan,
    )

    if settings.cors_origins:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    register_exception_handlers(application)

    # Root liveness/readiness probes (unversioned)
    application.include_router(health_router)

    # Versioned API routes (/api/v1/...)
    application.include_router(api_router, prefix=settings.API_V1_PREFIX)

    return application


app = create_app()
