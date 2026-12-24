"""Pydantic schemas for the Disputes domain."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.api.schemas import ApiSchema
from app.banking.disputes.models import DisputeStatus

DEFAULT_PAGE = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class DisputeCreateRequest(BaseModel):
    """Customer request to dispute a completed transaction (awaits admin approval)."""

    transaction_id: uuid.UUID
    reason: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=2000)

    @field_validator("reason", "description")
    @classmethod
    def strip_and_require_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must not be blank.")
        return stripped


class DisputeFilterParams(BaseModel):
    """Validated filtering and pagination parameters for listing disputes."""

    transaction_id: uuid.UUID | None = None
    status: DisputeStatus | None = None
    page: int = Field(default=DEFAULT_PAGE, ge=1)
    page_size: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)


class DisputeResponse(ApiSchema):
    """Public representation of a persisted customer Dispute."""

    id: uuid.UUID
    transaction_id: uuid.UUID
    reason: str
    description: str
    status: DisputeStatus
    resolved_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class DisputeListResponse(ApiSchema):
    """Paginated wrapper for a customer's disputes."""

    items: list[DisputeResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
