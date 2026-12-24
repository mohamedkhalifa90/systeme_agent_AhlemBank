"""Pydantic schemas for the administrative Approvals domain."""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import AliasChoices, BaseModel, Field, field_validator

from app.api.schemas import ApiSchema
from app.banking.approvals.models import ApprovalDecision
from app.banking.cards.models import CardRequestStatus, CardRequestType, CardStatus
from app.banking.disputes.models import DisputeStatus
from app.banking.transactions.models import (
    TransactionDirection,
    TransactionStatus,
    TransactionType,
)

DEFAULT_PAGE = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class ApprovalRequestType(str, enum.Enum):
    """Administrative request types exposed by the unified approval queue."""

    BLOCK = "BLOCK"
    UNBLOCK = "UNBLOCK"
    DISPUTE = "DISPUTE"


class ApprovalQueueStatus(str, enum.Enum):
    """Derived administrative decision state for a pending or decided request."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    OTHER = "OTHER"


class ApprovalFilterParams(BaseModel):
    """Validated filtering and pagination parameters for listing approvals."""

    status: ApprovalQueueStatus | None = None
    request_type: ApprovalRequestType | None = None
    page: int = Field(default=DEFAULT_PAGE, ge=1)
    page_size: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)


class ApprovalQueueItemResponse(ApiSchema):
    """Unified queue item for a CardRequest or Dispute awaiting/decided request.

    ``id`` is the underlying CardRequest or Dispute identifier exposed as the
    ``target_id`` path parameter — it is NOT an ``Approval`` row ID.
    ``Approval`` rows remain immutable decision records created only when an
    administrator approves or rejects.
    """

    id: uuid.UUID
    request_type: ApprovalRequestType
    status: ApprovalQueueStatus
    target_status: str
    customer_id: uuid.UUID
    card_id: uuid.UUID | None = None
    transaction_id: uuid.UUID | None = None
    decision: ApprovalDecision | None = None
    reviewer_id: uuid.UUID | None = None
    decided_at: datetime | None = None
    approval_version: int | None = None
    created_at: datetime
    updated_at: datetime


class ApprovalListResponse(ApiSchema):
    """Paginated wrapper for the administrative approval queue."""

    items: list[ApprovalQueueItemResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class CardRequestApprovalDetail(ApiSchema):
    """Card request details exposed to a Banking Administrator."""

    id: uuid.UUID
    card_id: uuid.UUID
    request_type: CardRequestType
    reason: str
    status: CardRequestStatus
    processed_at: datetime | None = None
    card_status: CardStatus
    masked_number: str
    created_at: datetime
    updated_at: datetime


class TransactionApprovalDetail(ApiSchema):
    """Minimal transaction context for an administrative dispute review."""

    id: uuid.UUID
    account_id: uuid.UUID
    transaction_type: TransactionType
    direction: TransactionDirection
    amount: Decimal
    currency: str
    status: TransactionStatus
    transaction_date: datetime
    description: str


class DisputeApprovalDetail(ApiSchema):
    """Dispute details exposed to a Banking Administrator."""

    id: uuid.UUID
    transaction_id: uuid.UUID
    reason: str
    description: str
    status: DisputeStatus
    resolved_at: datetime | None = None
    transaction: TransactionApprovalDetail | None = None
    created_at: datetime
    updated_at: datetime


class ApprovalDecisionResponse(ApiSchema):
    """Persisted Approval decision record.

    ``approval_version`` is fixed at 1: each target accepts exactly one
    administrative decision, and repeat decisions are rejected with 409.
    """

    id: uuid.UUID
    reviewer_id: uuid.UUID
    card_request_id: uuid.UUID | None = None
    dispute_id: uuid.UUID | None = None
    decision: ApprovalDecision
    comment: str | None = None
    approval_version: int
    decided_at: datetime
    created_at: datetime


class ApprovalDetailResponse(ApiSchema):
    """Administrative detail view for one CardRequest or Dispute approval target."""

    id: uuid.UUID
    request_type: ApprovalRequestType
    status: ApprovalQueueStatus
    target_status: str
    customer_id: uuid.UUID
    card_request: CardRequestApprovalDetail | None = None
    dispute: DisputeApprovalDetail | None = None
    decisions: list[ApprovalDecisionResponse]
    created_at: datetime
    updated_at: datetime


class ApprovalApproveRequest(BaseModel):
    """Optional administrative comment for an approval decision."""

    comment: str | None = Field(
        default=None,
        max_length=1000,
        validation_alias=AliasChoices("comment", "reason"),
    )

    @field_validator("comment")
    @classmethod
    def normalize_optional_comment(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class ApprovalRejectRequest(BaseModel):
    """Administrative rejection request; a non-blank reason/comment is required."""

    comment: str = Field(
        min_length=1,
        max_length=1000,
        validation_alias=AliasChoices("comment", "reason"),
    )

    @field_validator("comment")
    @classmethod
    def strip_and_require_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("comment must not be blank.")
        return stripped
