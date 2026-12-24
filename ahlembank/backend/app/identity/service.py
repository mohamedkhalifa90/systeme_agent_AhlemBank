"""Authentication business service (Phase 4.6).

Framework-agnostic: credential verification, JWT issuance, refresh-token
rotation/revocation with reuse detection, login rate limiting, and
append-only security audit events. All mutations commit or roll back as one
transaction.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.banking.audit.repository import AuditRepository
from app.core.config import Settings
from app.core.exceptions import (
    ForbiddenError,
    RateLimitError,
    UnauthorizedError,
)
from app.identity.authentication import (
    generate_refresh_token,
    hash_refresh_token,
    login_rate_limiter,
    verify_password,
)
from app.identity.jwt_handler import create_access_token
from app.identity.models import User
from app.identity.repository import RefreshTokenRepository, UserRepository
from app.identity.schemas import TokenResponse


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class AuthService:
    """Login, refresh, and logout workflows."""

    def __init__(
        self,
        db: Session,
        users: UserRepository,
        refresh_tokens: RefreshTokenRepository,
        audit_repository: AuditRepository,
        settings: Settings,
    ) -> None:
        self._db = db
        self._users = users
        self._tokens = refresh_tokens
        self._audit = audit_repository
        self._settings = settings

    # ------------------------------------------------------------------
    # Login
    # ------------------------------------------------------------------

    def login(self, *, email: str, password: str, rate_limit_key: str) -> TokenResponse:
        """Authenticate credentials and issue an access/refresh token pair."""
        settings = self._settings
        if not login_rate_limiter.hit(
            rate_limit_key,
            max_attempts=settings.LOGIN_RATE_LIMIT_MAX_ATTEMPTS,
            window_seconds=settings.LOGIN_RATE_LIMIT_WINDOW_SECONDS,
        ):
            raise RateLimitError("Too many login attempts. Try again later.")

        user = self._users.get_by_email(email)
        password_ok = user is not None and verify_password(user.password_hash, password)
        if user is None or not password_ok:
            self._record_auth_event(
                action="AUTH_LOGIN_FAILURE",
                actor_user_id=user.id if user else None,
                entity_id=str(user.id) if user else "unregistered",
            )
            raise UnauthorizedError("Invalid email or password.")

        if not user.is_active:
            self._record_auth_event(
                action="AUTH_LOGIN_FAILURE",
                actor_user_id=user.id,
                entity_id=str(user.id),
            )
            raise ForbiddenError("Account is disabled.")

        login_rate_limiter.reset(rate_limit_key)
        token_response = self._issue_token_pair(user)
        self._record_auth_event(
            action="AUTH_LOGIN_SUCCESS",
            actor_user_id=user.id,
            entity_id=str(user.id),
        )
        self._db.commit()
        return token_response

    # ------------------------------------------------------------------
    # Refresh (rotation with reuse detection)
    # ------------------------------------------------------------------

    def refresh(self, *, refresh_token: str) -> TokenResponse:
        """Rotate a valid refresh token into a new access/refresh pair."""
        token = self._tokens.get_by_token_hash(hash_refresh_token(refresh_token))
        if token is None:
            raise UnauthorizedError("Invalid refresh token.")

        now = _utc_now()
        if token.revoked_at is not None:
            # Reuse of a rotated/revoked token: contain the compromise by
            # revoking every active token for the account.
            self._tokens.revoke_all_for_user(token.user_id, revoked_at=now)
            self._record_event(
                action="REFRESH_TOKEN_REUSE_DETECTED",
                actor_user_id=token.user_id,
                entity_type="refresh_token",
                entity_id=str(token.id),
                details={"reason": "revoked_token_reuse"},
            )
            self._db.commit()
            raise UnauthorizedError("Refresh token has been revoked.")

        if token.expires_at <= now:
            self._tokens.revoke(token, revoked_at=now)
            self._db.commit()
            raise UnauthorizedError("Refresh token has expired.")

        user = token.user
        if user is None or not user.is_active:
            raise ForbiddenError("Account is disabled.")

        self._tokens.revoke(token, revoked_at=now)
        token_response = self._issue_token_pair(user)
        self._record_event(
            action="TOKEN_REFRESHED",
            actor_user_id=user.id,
            entity_type="refresh_token",
            entity_id=str(token.id),
            details={"rotated": True},
        )
        self._db.commit()
        return token_response

    # ------------------------------------------------------------------
    # Logout (idempotent revocation)
    # ------------------------------------------------------------------

    def logout(self, *, refresh_token: str) -> None:
        """Revoke the presented refresh token; unknown tokens are ignored."""
        token = self._tokens.get_by_token_hash(hash_refresh_token(refresh_token))
        if token is None or token.revoked_at is not None:
            return
        self._tokens.revoke(token, revoked_at=_utc_now())
        self._record_event(
            action="TOKEN_REVOKED",
            actor_user_id=token.user_id,
            entity_type="refresh_token",
            entity_id=str(token.id),
        )
        self._db.commit()

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _issue_token_pair(self, user: User) -> TokenResponse:
        """Create a refresh-token row and sign a new access token."""
        pdi = user.customer.pdi if user.customer is not None else None
        role = user.role.name.value
        access_token, expires_in = create_access_token(
            user_id=user.id,
            role=role,
            pdi=pdi,
            settings=self._settings,
        )
        raw_refresh = generate_refresh_token()
        self._tokens.create(
            user_id=user.id,
            token_hash=hash_refresh_token(raw_refresh),
            expires_at=_utc_now()
            + timedelta(seconds=self._settings.REFRESH_TOKEN_TTL_SECONDS),
        )
        self._db.flush()
        return TokenResponse(
            access_token=access_token,
            token_type="bearer",
            expires_in=expires_in,
            refresh_token=raw_refresh,
        )

    def _record_auth_event(
        self,
        *,
        action: str,
        actor_user_id: uuid.UUID | None,
        entity_id: str,
    ) -> None:
        """Persist a security audit event and commit it independently."""
        try:
            self._record_event(
                action=action,
                actor_user_id=actor_user_id,
                entity_type="user",
                entity_id=entity_id,
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

    def _record_event(
        self,
        *,
        action: str,
        actor_user_id: uuid.UUID | None,
        entity_type: str,
        entity_id: str,
        details: dict | None = None,
    ) -> None:
        self._audit.record(
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details=details,
        )
