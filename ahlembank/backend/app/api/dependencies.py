"""Common FastAPI dependencies shared across API routers.

Reuses SQLAlchemy session management from app.core.database and Settings from
app.core.config without duplicating configuration. get_current_user verifies
HS256 Bearer JWTs (Phase 4.6), enforces User.is_active, and fails closed with
UnauthorizedError whenever authentication cannot be established.
"""

import uuid
from typing import Annotated, Any

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.agents.auth import AgentAuthContext
from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.identity.jwt_handler import decode_access_token
from app.identity.models import RoleName
from app.identity.repository import UserRepository


class CurrentUserContext(BaseModel):
    """Interface contract representing the authenticated actor context."""

    user_id: uuid.UUID
    role: str
    pdi: str | None = None
    customer_id: uuid.UUID | None = None


_bearer_scheme = HTTPBearer(auto_error=False)


def get_token_claims(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
    ],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Extract and verify the Bearer JWT, returning validated claims.

    Runs before any database dependency so missing/invalid tokens fail with
    401 without requiring database connectivity.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Authentication credentials are missing.")
    return decode_access_token(credentials.credentials, settings)


def resolve_current_user_context(claims: dict[str, Any], db: Session) -> CurrentUserContext:
    """Build the authenticated actor context from verified JWT claims.

    Framework-agnostic core shared by the FastAPI dependency and the MCP
    server: loads the user (source of truth for role and customer) and rejects
    unknown or inactive accounts. Fails closed with UnauthorizedError.
    """
    try:
        user_id = uuid.UUID(str(claims["sub"]))
    except (ValueError, AttributeError, TypeError) as exc:
        raise UnauthorizedError("Invalid or expired access token.") from exc

    user = UserRepository(db).get_by_id(user_id)
    if user is None or not user.is_active:
        raise UnauthorizedError("User account is not active.")

    customer_id = user.customer.id if user.customer is not None else None
    pdi = user.customer.pdi if user.customer is not None else None
    return CurrentUserContext(
        user_id=user.id,
        role=user.role.name.value,
        pdi=pdi,
        customer_id=customer_id,
    )


def get_current_user(
    claims: Annotated[dict[str, Any], Depends(get_token_claims)],
    db: Annotated[Session, Depends(get_db)],
) -> CurrentUserContext:
    """Resolve the authenticated actor from verified JWT claims.

    Delegates to resolve_current_user_context after token verification.
    """
    return resolve_current_user_context(claims, db)


def get_current_customer_id(
    current_user: Annotated[CurrentUserContext, Depends(get_current_user)],
) -> uuid.UUID:
    """Extract the authenticated retail customer's ID from the verified user context.

    Never accepts a customer_id from request parameters or payloads.
    """
    if (
        current_user.role != RoleName.BANKING_CLIENT.value
        or current_user.customer_id is None
    ):
        raise ForbiddenError("Access is restricted to authenticated retail customers.")
    return current_user.customer_id


def get_agent_auth_context(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
    ],
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db)],
) -> AgentAuthContext:
    """Build the request-scoped AgentAuthContext for agent invocations.

    Verifies the Bearer JWT, resolves identity from the database (role,
    is_active, customer), enforces the BANKING_CLIENT customer gate, and
    carries the raw access token for request-scoped MCP calls. The token
    is never persisted — it lives only in the returned context.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Authentication credentials are missing.")
    claims = decode_access_token(credentials.credentials, settings)
    user_ctx = resolve_current_user_context(claims, db)
    if (
        user_ctx.role != RoleName.BANKING_CLIENT.value
        or user_ctx.customer_id is None
    ):
        raise ForbiddenError(
            "Access is restricted to authenticated retail customers."
        )
    return AgentAuthContext(
        user_id=user_ctx.user_id,
        role=user_ctx.role,
        access_token=credentials.credentials,
        customer_id=user_ctx.customer_id,
        pdi=user_ctx.pdi,
    )


def get_current_banking_admin(
    current_user: Annotated[CurrentUserContext, Depends(get_current_user)],
) -> CurrentUserContext:
    """Return the authenticated Banking Administrator context.

    Only BANKING_ADMIN may perform banking approval operations. BANKING_CLIENT
    and SYSTEM_ADMIN are denied; identity always comes from the verified context.
    """
    if current_user.role != RoleName.BANKING_ADMIN.value:
        raise ForbiddenError("Access is restricted to banking administrators.")
    return current_user


DbSession = Annotated[Session, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_settings)]
CurrentUser = Annotated[CurrentUserContext, Depends(get_current_user)]
CurrentCustomerId = Annotated[uuid.UUID, Depends(get_current_customer_id)]
CurrentBankingAdmin = Annotated[CurrentUserContext, Depends(get_current_banking_admin)]
CurrentAgentAuth = Annotated[AgentAuthContext, Depends(get_agent_auth_context)]

__all__ = [
    "AppSettings",
    "CurrentAgentAuth",
    "CurrentBankingAdmin",
    "CurrentCustomerId",
    "CurrentUser",
    "CurrentUserContext",
    "DbSession",
    "get_agent_auth_context",
    "get_current_banking_admin",
    "get_current_customer_id",
    "get_current_user",
    "get_db",
    "get_settings",
    "get_token_claims",
    "resolve_current_user_context",
]
