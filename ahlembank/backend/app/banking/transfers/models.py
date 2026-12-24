"""Transfers domain SQLAlchemy models (Beneficiary and Transfer)."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.banking.accounts.models import Account
    from app.banking.transactions.models import Transaction
    from app.identity.models import Customer


class TransferStatus(str, enum.Enum):
    """Transfer workflow lifecycle defined in Phase 1."""

    DRAFT = "DRAFT"
    PENDING_CLIENT_CONFIRMATION = "PENDING_CLIENT_CONFIRMATION"
    CONFIRMED = "CONFIRMED"
    EXECUTED = "EXECUTED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


class Beneficiary(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Saved transfer beneficiary belonging to a Customer.

    Supports both internal AhlemBank accounts (is_internal=True, optionally
    linked via internal_account_id) and external bank accounts.
    """

    __tablename__ = "beneficiaries"
    __table_args__ = (
        UniqueConstraint(
            "customer_id",
            "account_number",
            "bank_name",
            name="uq_beneficiaries_customer_account_bank",
        ),
        CheckConstraint("btrim(name) <> ''", name="name_not_blank"),
        CheckConstraint("btrim(bank_name) <> ''", name="bank_name_not_blank"),
        CheckConstraint("btrim(account_number) <> ''", name="account_number_not_blank"),
        CheckConstraint(
            "(is_internal = true) OR (internal_account_id IS NULL)",
            name="external_beneficiary_no_internal_account",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    bank_name: Mapped[str] = mapped_column(String(150), nullable=False)
    account_number: Mapped[str] = mapped_column(String(34), nullable=False, index=True)
    is_internal: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    internal_account_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default="true",
    )

    customer: Mapped[Customer] = relationship(back_populates="beneficiaries")
    internal_account: Mapped[Account | None] = relationship(
        back_populates="internal_beneficiaries"
    )
    transfers: Mapped[list[Transfer]] = relationship(back_populates="beneficiary")


class Transfer(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Bank transfer business workflow record (separate from ledger Transactions)."""

    __tablename__ = "transfers"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("currency ~ '^[A-Z]{3}$'", name="currency_iso_format"),
        CheckConstraint("btrim(idempotency_key) <> ''", name="idempotency_key_not_blank"),
        CheckConstraint("confirmation_version >= 1", name="confirmation_version_positive"),
        CheckConstraint(
            "btrim(beneficiary_snapshot_name) <> ''",
            name="snapshot_name_not_blank",
        ),
        CheckConstraint(
            "btrim(beneficiary_snapshot_bank_name) <> ''",
            name="snapshot_bank_name_not_blank",
        ),
        CheckConstraint(
            "btrim(beneficiary_snapshot_account_number) <> ''",
            name="snapshot_account_number_not_blank",
        ),
        CheckConstraint(
            "(status NOT IN ('CONFIRMED', 'EXECUTED')) OR (confirmed_at IS NOT NULL)",
            name="confirmed_requires_timestamp",
        ),
        CheckConstraint(
            "(status <> 'EXECUTED') OR (executed_at IS NOT NULL)",
            name="executed_requires_timestamp",
        ),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    source_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("accounts.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    beneficiary_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("beneficiaries.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3),
        nullable=False,
        default="TND",
        server_default="TND",
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[TransferStatus] = mapped_column(
        SAEnum(TransferStatus, name="transfer_status", native_enum=True, create_constraint=True),
        nullable=False,
        default=TransferStatus.DRAFT,
        server_default=TransferStatus.DRAFT.value,
        index=True,
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        unique=True,
        index=True,
    )
    confirmation_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Immutable snapshot of beneficiary details captured at preparation time
    beneficiary_snapshot_name: Mapped[str] = mapped_column(String(150), nullable=False)
    beneficiary_snapshot_bank_name: Mapped[str] = mapped_column(String(150), nullable=False)
    beneficiary_snapshot_account_number: Mapped[str] = mapped_column(String(34), nullable=False)
    beneficiary_snapshot_is_internal: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )

    customer: Mapped[Customer] = relationship(back_populates="transfers")
    source_account: Mapped[Account] = relationship(back_populates="outgoing_transfers")
    beneficiary: Mapped[Beneficiary] = relationship(back_populates="transfers")
    transactions: Mapped[list[Transaction]] = relationship(back_populates="transfer")
