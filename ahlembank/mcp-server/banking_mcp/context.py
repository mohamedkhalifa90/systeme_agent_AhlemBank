"""Per-request authenticated identity context for MCP tool calls.

The AuthContext is stored in a ContextVar by the JWT auth middleware so each
concurrent MCP session/request gets an isolated value that is always reset in
a finally block. Tools must read identity exclusively through get_auth_context
— never from tool arguments.
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass


@dataclass(frozen=True)
class AuthContext:
    """Trusted identity resolved from the verified Bearer JWT + database."""

    user_id: uuid.UUID
    role: str
    pdi: str | None = None
    customer_id: uuid.UUID | None = None


_auth_context: ContextVar[AuthContext | None] = ContextVar(
    "ahlembank_mcp_auth_context", default=None
)


def get_auth_context() -> AuthContext:
    """Return the current request's AuthContext or fail closed."""
    ctx = _auth_context.get()
    if ctx is None:
        raise PermissionError("No authenticated MCP session context.")
    return ctx


def set_auth_context(ctx: AuthContext) -> Token:
    """Set the AuthContext for the current async context; returns reset token."""
    return _auth_context.set(ctx)


def reset_auth_context(token: Token) -> None:
    """Restore the previous ContextVar value (call in finally)."""
    _auth_context.reset(token)
