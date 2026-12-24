"""Approvals domain SQLAlchemy models."""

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
    Integer,
    Text,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.banking.cards.models import CardRequest
    from app.banking.disputes.models import Dispute
    from app.identity.models import User


class ApprovalDecision(str, enum.Enum):
    """Decision recorded by a Banking Administrator."""

    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class Approval(UUIDPrimaryKeyMixin, Base):
    """Administrative approval/rejection decision for exactly one request type.

    Must reference either a CardRequest OR a Dispute, never both and never neither.
    """

    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint(
            "(card_request_id IS NOT NULL AND dispute_id IS NULL) "
            "OR (card_request_id IS NULL AND dispute_id IS NOT NULL)",
            name="exactly_one_target_request",
        ),
        CheckConstraint("approval_version >= 1", name="approval_version_positive"),
    )

    reviewer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    card_request_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("card_requests.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    dispute_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("disputes.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    decision: Mapped[ApprovalDecision] = mapped_column(
        SAEnum(
            ApprovalDecision,
            name="approval_decision",
            native_enum=True,
            create_constraint=True,
        ),
        nullable=False,
    )
    comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    approval_version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default="1",
    )
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    reviewer: Mapped[User] = relationship(back_populates="approvals")
    card_request: Mapped[CardRequest | None] = relationship(back_populates="approvals")
    dispute: Mapped[Dispute | None] = relationship(back_populates="approvals")
