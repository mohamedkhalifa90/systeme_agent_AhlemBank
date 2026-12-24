"""JWT access-token signing and verification (Phase 4.6, HS256).

Implements the Phase 2 PDI contract: tokens carry ``sub`` (user id), ``pdi``,
``role``, ``iss``, ``aud``, ``iat`` and ``exp``. No balances, transaction
history, or other sensitive banking data is embedded in tokens.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from jwt import PyJWTError

from app.core.config import Settings
from app.core.exceptions import ServiceUnavailableError, UnauthorizedError

_ACCESS_TOKEN_TYPE = "access"


def _require_signing_key(settings: Settings) -> str:
    """Return the configured JWT secret or fail closed."""
    if not settings.JWT_SECRET_KEY:
        raise ServiceUnavailableError("JWT authentication is not configured.")
    return settings.JWT_SECRET_KEY


def create_access_token(
    *,
    user_id: uuid.UUID,
    role: str,
    pdi: str | None,
    settings: Settings,
) -> tuple[str, int]:
    """Sign a short-lived access token and return ``(token, expires_in)``."""
    now = datetime.now(timezone.utc)
    expires_in = settings.ACCESS_TOKEN_TTL_SECONDS
    claims: dict[str, Any] = {
        "sub": str(user_id),
        "role": role,
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
        "iat": now,
        "exp": now + timedelta(seconds=expires_in),
        "type": _ACCESS_TOKEN_TYPE,
        # Unique token identifier: guarantees distinct tokens even when two
        # are issued within the same second (identical iat/exp/claims).
        "jti": str(uuid.uuid4()),
    }
    if pdi is not None:
        claims["pdi"] = pdi
    token = jwt.encode(
        claims,
        _require_signing_key(settings),
        algorithm=settings.JWT_ALGORITHM,
    )
    return token, expires_in


def decode_access_token(token: str, settings: Settings) -> dict[str, Any]:
    """Verify signature, expiry, issuer and audience; return validated claims.

    Raises UnauthorizedError for any invalid, expired, or mis-scoped token.
    """
    try:
        claims = jwt.decode(
            token,
            _require_signing_key(settings),
            algorithms=[settings.JWT_ALGORITHM],
            issuer=settings.JWT_ISSUER,
            audience=settings.JWT_AUDIENCE,
            options={"require": ["sub", "role", "iat", "exp", "type", "jti"]},
        )
    except PyJWTError as exc:
        raise UnauthorizedError("Invalid or expired access token.") from exc
    if claims.get("type") != _ACCESS_TOKEN_TYPE:
        raise UnauthorizedError("Invalid or expired access token.")
    try:
        uuid.UUID(str(claims["sub"]))
    except (ValueError, AttributeError, TypeError) as exc:
        raise UnauthorizedError("Invalid or expired access token.") from exc
    return claims
