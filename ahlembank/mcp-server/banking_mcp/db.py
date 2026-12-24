"""Per-call SQLAlchemy session helper for MCP tools.

Reuses the backend session factory so the MCP server shares the same engine,
pool, and transaction conventions as the FastAPI application. Each tool call
gets its own Session; services own commit/rollback exactly as in the API.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy.orm import Session

# Register every backend model in the shared declarative registry before any
# query. The FastAPI app gets this transitively via the API router import
# chain; the MCP process must do it explicitly or mapper configuration fails
# on string relationships (e.g. CardRequest/Dispute -> Approval).
import app.core.model_registry  # noqa: F401
from app.core.database import get_session_factory


@contextmanager
def session_scope() -> Iterator[Session]:
    """Yield a fresh Session and always close it afterwards."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
