"""Authentication HTTP router (Phase 4.6 — login, refresh, logout)."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response, status

from app.api.dependencies import AppSettings, DbSession
from app.api.schemas import ErrorResponse
from app.banking.audit.repository import AuditRepository
from app.identity.repository import RefreshTokenRepository, UserRepository
from app.identity.schemas import LoginRequest, RefreshRequest, TokenResponse
from app.identity.service import AuthService

router = APIRouter(prefix="/auth", tags=["Auth"])

_AUTH_RESPONSES = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
}
_TOKEN_RESPONSES = {
    **_AUTH_RESPONSES,
    status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
    status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
}


def _get_service(db: DbSession, settings: AppSettings) -> AuthService:
    return AuthService(
        db,
        UserRepository(db),
        RefreshTokenRepository(db),
        AuditRepository(db),
        settings,
    )


@router.post(
    "/login",
    response_model=TokenResponse,
    responses=_TOKEN_RESPONSES,
)
def login(
    payload: LoginRequest,
    request: Request,
    db: DbSession,
    settings: AppSettings,
) -> TokenResponse:
    """Authenticate credentials and issue an access/refresh token pair."""
    client_host = request.client.host if request.client else "unknown"
    rate_limit_key = f"{client_host}|{payload.email}"
    return _get_service(db, settings).login(
        email=payload.email,
        password=payload.password,
        rate_limit_key=rate_limit_key,
    )


@router.post(
    "/refresh",
    response_model=TokenResponse,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
    },
)
def refresh(
    payload: RefreshRequest,
    db: DbSession,
    settings: AppSettings,
) -> TokenResponse:
    """Rotate a valid refresh token into a new access/refresh pair."""
    return _get_service(db, settings).refresh(refresh_token=payload.refresh_token)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
    },
)
def logout(
    payload: RefreshRequest,
    db: DbSession,
    settings: AppSettings,
) -> Response:
    """Revoke the presented refresh token (idempotent)."""
    _get_service(db, settings).logout(refresh_token=payload.refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
