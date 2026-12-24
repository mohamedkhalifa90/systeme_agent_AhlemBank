"""Identity and Access Management SQLAlchemy models.

Entities:
- Role: BANKING_CLIENT, BANKING_ADMIN, SYSTEM_ADMIN
- User: authentication credentials (password hash only) and role link
- Customer: retail customer profile with unique PDI (1:1 with User)
- RefreshToken: hashed refresh token lifecycle (expiration & revocation)
"""

from __future__ import annotations

import enum
import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.banking.accounts.models import Account
    from app.banking.approvals.models import Approval
    from app.banking.audit.models import AuditLog
    from app.banking.cards.models import CardRequest
    from app.banking.disputes.models import Dispute
    from app.banking.transfers.models import Beneficiary, Transfer
    from app.memory.short_term.models import Conversation


class RoleName(str, enum.Enum):
    """System-wide RBAC roles defined in Phase 1."""

    BANKING_CLIENT = "BANKING_CLIENT"
    BANKING_ADMIN = "BANKING_ADMIN"
    SYSTEM_ADMIN = "SYSTEM_ADMIN"


class Role(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Role assigned to each AhlemBank user."""

    __tablename__ = "roles"

    name: Mapped[RoleName] = mapped_column(
        SAEnum(RoleName, name="role_name", native_enum=True, create_constraint=True),
        nullable=False,
        unique=True,
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    users: Mapped[list[User]] = relationship(back_populates="role")


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Authenticated user account (clients, banking admins, system admins)."""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("btrim(email) <> ''", name="email_not_blank"),
        CheckConstraint("btrim(password_hash) <> ''", name="password_hash_not_blank"),
    )

    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default="true")
    role_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("roles.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    role: Mapped[Role] = relationship(back_populates="users")
    customer: Mapped[Customer | None] = relationship(back_populates="user", uselist=False)
    refresh_tokens: Mapped[list[RefreshToken]] = relationship(back_populates="user")
    approvals: Mapped[list[Approval]] = relationship(back_populates="reviewer")
    audit_logs: Mapped[list[AuditLog]] = relationship(back_populates="actor")


class Customer(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Individual retail customer profile linked 1:1 with a User."""

    __tablename__ = "customers"
    __table_args__ = (
        CheckConstraint("btrim(pdi) <> ''", name="pdi_not_blank"),
        CheckConstraint("btrim(first_name) <> ''", name="first_name_not_blank"),
        CheckConstraint("btrim(last_name) <> ''", name="last_name_not_blank"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
        index=True,
    )
    pdi: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)

    user: Mapped[User] = relationship(back_populates="customer")
    accounts: Mapped[list[Account]] = relationship(back_populates="customer")
    beneficiaries: Mapped[list[Beneficiary]] = relationship(back_populates="customer")
    transfers: Mapped[list[Transfer]] = relationship(back_populates="customer")
    card_requests: Mapped[list[CardRequest]] = relationship(back_populates="customer")
    disputes: Mapped[list[Dispute]] = relationship(back_populates="customer")
    conversations: Mapped[list[Conversation]] = relationship(back_populates="customer")


class RefreshToken(UUIDPrimaryKeyMixin, Base):
    """Hashed refresh token supporting rotation and revocation."""

    __tablename__ = "refresh_tokens"
    __table_args__ = (
        CheckConstraint("btrim(token_hash) <> ''", name="token_hash_not_blank"),
        CheckConstraint("expires_at > created_at", name="expires_after_created"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    user: Mapped[User] = relationship(back_populates="refresh_tokens")
