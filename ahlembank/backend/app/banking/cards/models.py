"""Cards domain SQLAlchemy models (Card and CardRequest)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    SmallInteger,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.banking.accounts.models import Account
    from app.banking.approvals.models import Approval
    from app.identity.models import Customer


class CardType(str, enum.Enum):
    """Supported simulated payment card types."""

    DEBIT = "DEBIT"
    CREDIT = "CREDIT"
    PREPAID = "PREPAID"


class CardStatus(str, enum.Enum):
    """Card operational state (independent of CardRequest status per Phase 1)."""

    ACTIVE = "ACTIVE"
    BLOCKED = "BLOCKED"


class CardRequestType(str, enum.Enum):
    """Supported administrative card management request types."""

    BLOCK = "BLOCK"
    UNBLOCK = "UNBLOCK"


class CardRequestStatus(str, enum.Enum):
    """Card request workflow lifecycle defined in Phase 1."""

    REQUESTED = "REQUESTED"
    PENDING_ADMIN_APPROVAL = "PENDING_ADMIN_APPROVAL"
    APPROVED = "APPROVED"
    EXECUTED = "EXECUTED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class Card(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Simulated payment card storing only masked card numbers."""

    __tablename__ = "cards"
    __table_args__ = (
        CheckConstraint(
            r"masked_number ~ '^(\*{4} ){3}[0-9]{4}$'",
            name="masked_number_format",
        ),
        CheckConstraint(
            "expiration_month BETWEEN 1 AND 12",
            name="expiration_month_range",
        ),
        CheckConstraint(
            "expiration_year >= 2000",
            name="expiration_year_min",
        ),
    )

    account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    masked_number: Mapped[str] = mapped_column(String(19), nullable=False)
    card_type: Mapped[CardType] = mapped_column(
        SAEnum(CardType, name="card_type", native_enum=True, create_constraint=True),
        nullable=False,
    )
    expiration_month: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    expiration_year: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    status: Mapped[CardStatus] = mapped_column(
        SAEnum(CardStatus, name="card_status", native_enum=True, create_constraint=True),
        nullable=False,
        default=CardStatus.ACTIVE,
        server_default=CardStatus.ACTIVE.value,
    )

    account: Mapped[Account] = relationship(back_populates="cards")
    card_requests: Mapped[list[CardRequest]] = relationship(back_populates="card")


class CardRequest(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Customer request to block or unblock a card (requires Banking Admin approval)."""

    __tablename__ = "card_requests"
    __table_args__ = (
        CheckConstraint("btrim(reason) <> ''", name="reason_not_blank"),
    )

    card_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("cards.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    request_type: Mapped[CardRequestType] = mapped_column(
        SAEnum(CardRequestType, name="card_request_type", native_enum=True, create_constraint=True),
        nullable=False,
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[CardRequestStatus] = mapped_column(
        SAEnum(
            CardRequestStatus,
            name="card_request_status",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
        default=CardRequestStatus.REQUESTED,
        server_default=CardRequestStatus.REQUESTED.value,
        index=True,
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    card: Mapped[Card] = relationship(back_populates="card_requests")
    customer: Mapped[Customer] = relationship(back_populates="card_requests")
    approvals: Mapped[list[Approval]] = relationship(back_populates="card_request")
