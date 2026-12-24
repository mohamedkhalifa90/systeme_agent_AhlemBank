"""Disputes domain SQLAlchemy models."""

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
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.banking.approvals.models import Approval
    from app.banking.transactions.models import Transaction
    from app.identity.models import Customer


class DisputeStatus(str, enum.Enum):
    """Transaction dispute workflow lifecycle defined in Phase 1."""

    DRAFT = "DRAFT"
    PENDING_ADMIN_APPROVAL = "PENDING_ADMIN_APPROVAL"
    APPROVED = "APPROVED"
    REGISTERED = "REGISTERED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


class Dispute(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Customer transaction dispute requiring Banking Admin approval before registration."""

    __tablename__ = "disputes"
    __table_args__ = (
        CheckConstraint("btrim(reason) <> ''", name="reason_not_blank"),
        CheckConstraint("btrim(description) <> ''", name="description_not_blank"),
    )

    customer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("customers.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    transaction_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("transactions.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[DisputeStatus] = mapped_column(
        SAEnum(DisputeStatus, name="dispute_status", native_enum=True, create_constraint=True),
        nullable=False,
        default=DisputeStatus.DRAFT,
        server_default=DisputeStatus.DRAFT.value,
        index=True,
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    customer: Mapped[Customer] = relationship(back_populates="disputes")
    transaction: Mapped[Transaction] = relationship(back_populates="disputes")
    approvals: Mapped[list[Approval]] = relationship(back_populates="dispute")
