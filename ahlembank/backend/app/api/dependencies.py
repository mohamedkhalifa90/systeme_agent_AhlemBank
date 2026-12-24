"""Common FastAPI dependencies shared across API routers.

Reuses SQLAlchemy session management from app.core.database and Settings from
app.core.config without duplicating configuration. Full JWT authentication is
explicitly out of scope for Phase 4.2; get_current_user defines the interface
and fails closed with UnauthorizedError.
"""

import uuid
from typing import Annotated

from fastapi import Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.database import get_db
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.identity.models import RoleName


class CurrentUserContext(BaseModel):
    """Interface contract representing the authenticated actor context."""

    user_id: uuid.UUID
    role: str
    pdi: str | None = None
    customer_id: uuid.UUID | None = None


def get_current_user() -> CurrentUserContext:
    """Dependency interface for resolving the authenticated user.

    Full JWT verification and PDI extraction will be implemented in a later phase.
    Fails closed rather than returning a mock authenticated user.
    """
    raise UnauthorizedError("Authentication is not yet configured.")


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

__all__ = [
    "AppSettings",
    "CurrentBankingAdmin",
    "CurrentCustomerId",
    "CurrentUser",
    "CurrentUserContext",
    "DbSession",
    "get_current_banking_admin",
    "get_current_customer_id",
    "get_current_user",
    "get_db",
    "get_settings",
]
