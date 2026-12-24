"""Shared helpers for read-only MCP banking tools.

Identity comes exclusively from the JWT-authenticated AuthContext — never
from tool arguments. customer_db() mirrors the REST dependency chain:
resolve customer identity, open a session, map AppException to ToolError.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager

from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from app.core.exceptions import AppException
from app.identity.models import RoleName

from banking_mcp.context import AuthContext, get_auth_context
from banking_mcp.db import session_scope


def _require_customer_ctx() -> AuthContext:
    """Return the AuthContext for a retail customer or fail closed."""
    try:
        ctx = get_auth_context()
    except PermissionError as exc:
        raise ToolError("No authenticated MCP session context.") from exc
    if ctx.role != RoleName.BANKING_CLIENT.value or ctx.customer_id is None:
        raise ToolError(
            "Access is restricted to authenticated retail customers."
        )
    return ctx


def require_customer_id() -> uuid.UUID:
    """Return the authenticated retail customer's ID or fail closed.

    Mirrors get_current_customer_id in app.api.dependencies: only
    BANKING_CLIENT users with a linked customer may use customer tools.
    """
    return _require_customer_ctx().customer_id  # type: ignore[return-value]


@contextmanager
def customer_db() -> Iterator[tuple[Session, uuid.UUID]]:
    """Yield (db session, customer_id) for a read-only tool call.

    AppException from services is converted to a ToolError so the MCP client
    receives a concise message instead of an internal traceback.
    """
    customer_id = require_customer_id()
    try:
        with session_scope() as db:
            yield db, customer_id
    except AppException as exc:
        raise ToolError(exc.message) from exc
    except ValidationError as exc:
        raise ToolError(_format_validation_error(exc)) from exc


@contextmanager
def customer_actor_db() -> Iterator[tuple[Session, uuid.UUID, uuid.UUID]]:
    """Yield (db session, customer_id, actor_user_id) for state-changing tools.

    actor_user_id is the authenticated user — used by backend services for
    audit attribution. Never accepted as a tool argument.
    """
    ctx = _require_customer_ctx()
    try:
        with session_scope() as db:
            yield db, ctx.customer_id, ctx.user_id  # type: ignore[misc]
    except AppException as exc:
        raise ToolError(exc.message) from exc
    except ValidationError as exc:
        raise ToolError(_format_validation_error(exc)) from exc


def _format_validation_error(exc: ValidationError) -> str:
    """Render pydantic field errors without echoing submitted values."""
    parts = []
    for err in exc.errors():
        loc = ".".join(str(p) for p in err.get("loc", ())) or "value"
        parts.append(f"{loc}: {err.get('msg', 'invalid value')}")
    return "Invalid parameters — " + "; ".join(parts)


def to_json(model: BaseModel) -> dict:
    """Serialize a service response schema to an LLM-friendly JSON dict."""
    return model.model_dump(mode="json")
