"""Request-scoped agent authentication context (Phase 6.2).

AgentAuthContext carries the verified identity + access token for ONE graph
invocation. It lives in a ContextVar — never in BankingState, never in
checkpoints, never in logs. The token field is repr=False so accidental
logging of the dataclass cannot leak it.

Isolation: ContextVar values are per async context — concurrent requests get
independent contexts, and callers must reset in ``finally`` (same pattern as
the MCP server's auth middleware).
"""

from __future__ import annotations

import uuid
from contextvars import ContextVar, Token
from dataclasses import dataclass, field

from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.identity.models import RoleName


@dataclass(frozen=True)
class AgentAuthContext:
    """Trusted identity + credential for a single agent graph invocation."""

    user_id: uuid.UUID
    role: str
    access_token: str = field(repr=False)  # never in repr/logs
    customer_id: uuid.UUID | None = None
    pdi: str | None = None


_auth_var: ContextVar[AgentAuthContext | None] = ContextVar(
    "ahlembank_agent_auth", default=None
)


def set_agent_auth_context(ctx: AgentAuthContext) -> Token:
    """Bind the context for the current async context; returns reset token."""
    return _auth_var.set(ctx)


def reset_agent_auth_context(token: Token) -> None:
    """Restore the previous value — always call in ``finally``."""
    _auth_var.reset(token)


def get_agent_auth_context() -> AgentAuthContext:
    """Return the current invocation's auth context or fail closed."""
    ctx = _auth_var.get()
    if ctx is None:
        raise UnauthorizedError("No authenticated agent context.")
    return ctx


def require_customer_agent_context() -> AgentAuthContext:
    """Return the context only for authenticated retail customers.

    Mirrors the REST/MCP customer gate: BANKING_CLIENT role with a linked
    customer_id. Fails closed with ForbiddenError otherwise.
    """
    ctx = get_agent_auth_context()
    if ctx.role != RoleName.BANKING_CLIENT.value or ctx.customer_id is None:
        raise ForbiddenError(
            "Access is restricted to authenticated retail customers."
        )
    return ctx
