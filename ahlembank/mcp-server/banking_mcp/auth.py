"""JWT authentication ASGI middleware for the MCP server (Phase 5.2).

Pure ASGI middleware (no BaseHTTPMiddleware) so ContextVar values propagate
correctly and are always reset in ``finally``. EVERY http request is
authenticated — there is no unauthenticated MCP endpoint and authentication
is not tied to MCP session initialization.
"""

from __future__ import annotations

import json
from typing import Any

from app.api.dependencies import resolve_current_user_context
from app.core.config import Settings
from app.core.exceptions import AppException, UnauthorizedError
from app.identity.jwt_handler import decode_access_token
from sqlalchemy.orm import Session

from banking_mcp.context import AuthContext, reset_auth_context, set_auth_context
from banking_mcp.db import session_scope

_STATUS_MAP: dict[type[AppException], int] = {
    UnauthorizedError: 401,
    AppException: 400,
}


def _extract_bearer_token(scope: dict[str, Any]) -> str | None:
    """Return the Bearer token from the Authorization header, or None."""
    for name, value in scope.get("headers", []):
        if name.lower() == b"authorization":
            scheme, _, token = value.decode("latin-1").partition(" ")
            if scheme.lower() == "bearer" and token.strip():
                return token.strip()
            return None
    return None


async def _send_json(
    send, *, status: int, code: str, message: str
) -> None:
    """Emit a minimal ErrorResponse-shaped JSON reply."""
    body = json.dumps(
        {"error": {"code": code, "message": message, "details": None}}
    ).encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json")],
        }
    )
    await send({"type": "http.response.body", "body": body})


class JWTAuthMiddleware:
    """Authenticate every HTTP request before it reaches the MCP app.

    Flow per request: extract Bearer token → verify JWT (signature, expiry,
    issuer, audience, required claims) → load user from DB (is_active enforced)
    → store AuthContext in a ContextVar → invoke downstream → reset ContextVar.
    """

    def __init__(self, app, *, settings: Settings) -> None:
        self.app = app
        self._settings = settings

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        token = _extract_bearer_token(scope)
        if token is None:
            await _send_json(
                send, status=401, code="UNAUTHORIZED",
                message="Authentication credentials are missing.",
            )
            return

        try:
            claims = decode_access_token(token, self._settings)
        except AppException as exc:
            await _send_json(
                send,
                status=_STATUS_MAP.get(type(exc), 400),
                code=exc.code,
                message=exc.message,
            )
            return

        try:
            with session_scope() as db:
                user_ctx = resolve_current_user_context(claims, db)
        except AppException as exc:
            await _send_json(
                send,
                status=_STATUS_MAP.get(type(exc), 400),
                code=exc.code,
                message=exc.message,
            )
            return
        except Exception:
            await _send_json(
                send, status=500, code="INTERNAL_SERVER_ERROR",
                message="An unexpected internal error occurred.",
            )
            return

        ctx = AuthContext(
            user_id=user_ctx.user_id,
            role=user_ctx.role,
            pdi=user_ctx.pdi,
            customer_id=user_ctx.customer_id,
        )
        cv_token = set_auth_context(ctx)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_auth_context(cv_token)
