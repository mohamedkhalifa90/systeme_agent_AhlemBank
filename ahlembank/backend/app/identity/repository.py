"""SQLAlchemy 2.0 repositories for identity authentication (Phase 4.6).

Pure data access: User lookup for credential verification and RefreshToken
persistence for rotation/revocation. No business rules, no FastAPI imports.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session, joinedload

from app.identity.models import RefreshToken, User


class UserRepository:
    """Data access for User accounts."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_by_email(self, email: str) -> User | None:
        """Return a User by email with role and customer eagerly loaded."""
        return self._db.scalar(
            select(User)
            .where(User.email == email)
            .options(joinedload(User.role), joinedload(User.customer))
        )

    def get_by_id(self, user_id: uuid.UUID) -> User | None:
        """Return a User by primary key with role and customer eagerly loaded."""
        return self._db.scalar(
            select(User)
            .where(User.id == user_id)
            .options(joinedload(User.role), joinedload(User.customer))
        )


class RefreshTokenRepository:
    """Data access for opaque refresh token lifecycle records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def create(
        self,
        *,
        user_id: uuid.UUID,
        token_hash: str,
        expires_at: datetime,
    ) -> RefreshToken:
        """Stage a new hashed refresh token in the current transaction."""
        token = RefreshToken(
            user_id=user_id,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        self._db.add(token)
        return token

    def get_by_token_hash(self, token_hash: str) -> RefreshToken | None:
        """Return a RefreshToken by its SHA-256 digest with user context loaded."""
        return self._db.scalar(
            select(RefreshToken)
            .where(RefreshToken.token_hash == token_hash)
            .options(
                joinedload(RefreshToken.user).joinedload(User.role),
                joinedload(RefreshToken.user).joinedload(User.customer),
            )
        )

    def revoke(self, token: RefreshToken, *, revoked_at: datetime) -> None:
        """Mark a refresh token as revoked."""
        token.revoked_at = revoked_at

    def revoke_all_for_user(self, user_id: uuid.UUID, *, revoked_at: datetime) -> int:
        """Revoke every active refresh token for a user (reuse containment).

        Returns the number of rows updated.
        """
        result = self._db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=revoked_at)
        )
        return int(result.rowcount or 0)
