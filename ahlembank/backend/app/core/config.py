"""Application configuration powered by environment variables."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

from app.core.constants import API_V1_PREFIX, APP_VERSION

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_ROOT_DIR = _BACKEND_DIR.parent


class Settings(BaseSettings):
    """Typed runtime settings loaded from environment variables / .env files."""

    model_config = SettingsConfigDict(
        env_file=(str(_ROOT_DIR / ".env"), str(_BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    # Application
    APP_NAME: str = "AhlemBank API"
    APP_VERSION: str = APP_VERSION
    APP_ENV: str = "development"
    APP_DEBUG: bool = False
    APP_HOST: str = "127.0.0.1"
    APP_PORT: int = 8000
    API_V1_PREFIX: str = API_V1_PREFIX
    LOG_LEVEL: str = "INFO"

    # Frontend URLs / CORS
    CLIENT_APP_URL: str | None = None
    ADMIN_APP_URL: str | None = None
    ALLOWED_ORIGINS: str | None = None

    # PostgreSQL (source of truth) — no hardcoded credentials
    POSTGRES_HOST: str | None = None
    POSTGRES_PORT: int = 5432
    POSTGRES_DB: str | None = None
    POSTGRES_USER: str | None = None
    POSTGRES_PASSWORD: str | None = Field(default=None, repr=False)
    DATABASE_URL: str | None = Field(default=None, repr=False)

    # SQLAlchemy pool / logging options
    DB_ECHO: bool = False
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 10

    # JWT authentication (Phase 4.6) — secret must come from the environment
    JWT_SECRET_KEY: str | None = Field(default=None, repr=False)
    JWT_ALGORITHM: str = "HS256"
    JWT_ISSUER: str = "AhlemBank"
    JWT_AUDIENCE: str = "AhlemBank-API"
    ACCESS_TOKEN_TTL_SECONDS: int = 900
    REFRESH_TOKEN_TTL_SECONDS: int = 60 * 60 * 24 * 30
    LOGIN_RATE_LIMIT_MAX_ATTEMPTS: int = 5
    LOGIN_RATE_LIMIT_WINDOW_SECONDS: int = 60

    # Banking MCP Server (Phase 5.5) — URL of the Streamable HTTP endpoint.
    # No default: the MCP client fails closed when unset.
    MCP_SERVER_URL: str | None = None
    MCP_CLIENT_TIMEOUT_SECONDS: float = 10.0

    # LangGraph agent checkpointing (Phase 6.2) — "memory" (dev/tests) or
    # "postgres" (durable, uses DATABASE_URL; tables owned by LangGraph).
    AGENT_CHECKPOINT_BACKEND: str = "memory"

    # Groq LLM for agent reasoning (Phase 6.4). No default key — the LLM
    # client fails closed when GROQ_API_KEY is unset. The key is repr=False
    # so it can never leak through settings dumps or logs.
    GROQ_API_KEY: str | None = Field(default=None, repr=False)
    GROQ_MODEL: str = "openai/gpt-oss-120b"
    GROQ_TIMEOUT_SECONDS: float = 30.0

    @model_validator(mode="before")
    @classmethod
    def _drop_empty_env_values(cls, data: object) -> object:
        """Treat ``KEY=`` (empty) .env entries as unset.

        Template .env files ship many ``KEY=`` placeholders; pydantic would
        otherwise feed "" into int/bool fields and fail validation. Empty
        strings are dropped so field defaults (or real env vars) apply.
        """
        if isinstance(data, dict):
            return {k: v for k, v in data.items() if v != ""}
        return data

    @model_validator(mode="after")
    def assemble_database_url(self) -> "Settings":
        """Build DATABASE_URL from individual POSTGRES_* variables if omitted."""
        if not self.DATABASE_URL and all(
            [
                self.POSTGRES_HOST,
                self.POSTGRES_DB,
                self.POSTGRES_USER,
                self.POSTGRES_PASSWORD is not None,
            ]
        ):
            self.DATABASE_URL = URL.create(
                drivername="postgresql+psycopg",
                username=self.POSTGRES_USER,
                password=self.POSTGRES_PASSWORD,
                host=self.POSTGRES_HOST,
                port=self.POSTGRES_PORT,
                database=self.POSTGRES_DB,
            ).render_as_string(hide_password=False)
        return self

    @property
    def is_development(self) -> bool:
        """Return True when running in local/development/test environments."""
        return self.APP_ENV.strip().lower() in {"development", "dev", "local", "test"}

    @property
    def cors_origins(self) -> list[str]:
        """Parse allowed CORS origins from ALLOWED_ORIGINS or frontend URLs."""
        if self.ALLOWED_ORIGINS is not None:
            return [
                origin.strip()
                for origin in self.ALLOWED_ORIGINS.split(",")
                if origin.strip()
            ]
        return [
            url.strip()
            for url in (self.CLIENT_APP_URL, self.ADMIN_APP_URL)
            if url and url.strip()
        ]

    def require_database_url(self) -> str:
        """Return the configured database URL or raise a clear configuration error."""
        if not self.DATABASE_URL:
            raise RuntimeError(
                "Database URL is not configured. Set DATABASE_URL or POSTGRES_HOST, "
                "POSTGRES_DB, POSTGRES_USER, and POSTGRES_PASSWORD in your environment or .env file."
            )
        return self.DATABASE_URL


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
