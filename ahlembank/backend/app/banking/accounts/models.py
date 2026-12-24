"""Accounts domain SQLAlchemy models."""

from __future__ import annotations

import enum
import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Enum as SAEnum,
    ForeignKey,
    Numeric,
    String,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.banking.cards.models import Card
    from app.banking.transactions.models import Transaction
    from app.banking.transfers.models import Beneficiary, Transfer
    from app.identity.models import Customer


class AccountType(str, enum.Enum):
    """Supported retail customer account types."""

    CHECKING = "CHECKING"
    SAVINGS = "SAVINGS"


class AccountStatus(str, enum.Enum):
    """Lifecycle status of a bank account."""

    ACTIVE = "ACTIVE"
    FROZEN = "FROZEN"
    CLOSED = "CLOSED"


class Account(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Simulated retail bank account owned by a single Customer."""

    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("btrim(account_number) <> ''", name="account_number_not_blank"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso_format"),
        CheckConstraint("overdraft_limit >= 0", name="overdraft_limit_non_negative"),
        CheckConstraint(
            "(allow_overdraft = false AND overdraft_limit = 0 AND balance >= 0) "
            "OR (allow_overdraft = true AND balance >= -overdraft_limit)",
            name="balance_respects_overdraft_rule",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    account_number: Mapped[str] = mapped_column(
        String(34),
        nullable=False,
        unique=True,
        index=True,
    )
    account_type: Mapped[AccountType] = mapped_column(
        SAEnum(AccountType, name="account_type", native_enum=True, create_constraint=True),
        nullable=False,
    )
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="TND",
        server_default="TND",
    )
    balance: Mapped[Decimal] = mapped_column(
        Numeric(18, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default="0.00",
    )
    allow_overdraft: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    overdraft_limit: Mapped[Decimal] = mapped_column(
        Numeric(18, 2),
        nullable=False,
        default=Decimal("0.00"),
        server_default="0.00",
    )
    status: Mapped[AccountStatus] = mapped_column(
        SAEnum(AccountStatus, name="account_status", native_enum=True, create_constraint=True),
        nullable=False,
        default=AccountStatus.ACTIVE,
        server_default=AccountStatus.ACTIVE.value,
    )

    customer: Mapped[Customer] = relationship(back_populates="accounts")
    transactions: Mapped[list[Transaction]] = relationship(back_populates="account")
    cards: Mapped[list[Card]] = relationship(back_populates="account")
    outgoing_transfers: Mapped[list[Transfer]] = relationship(back_populates="source_account")
    internal_beneficiaries: Mapped[list[Beneficiary]] = relationship(
        back_populates="internal_account"
    )
