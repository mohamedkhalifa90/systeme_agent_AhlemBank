"""Pydantic schemas for the Transactions domain (read-only API)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from app.api.schemas import ApiSchema
from app.banking.transactions.models import (
    TransactionDirection,
    TransactionStatus,
    TransactionType,
)

DEFAULT_PAGE = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class TransactionFilterParams(BaseModel):
    """Validated filtering and pagination parameters for listing transactions."""

    account_id: uuid.UUID | None = None
    start_date: datetime | None = None
    end_date: datetime | None = None
    transaction_type: TransactionType | None = None
    transaction_status: TransactionStatus | None = None
    page: int = Field(default=DEFAULT_PAGE, ge=1)
    page_size: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)


class TransactionResponse(ApiSchema):
    """Public representation of an account transaction owned by the caller."""

    id: uuid.UUID
    account_id: uuid.UUID
    transfer_id: uuid.UUID | None = None
    transaction_type: TransactionType
    direction: TransactionDirection
    amount: Decimal
    currency: str
    category: str | None = None
    description: str
    transaction_date: datetime
    status: TransactionStatus
    created_at: datetime
    updated_at: datetime


class TransactionListResponse(ApiSchema):
    """Paginated response wrapper for transaction history."""

    items: list[TransactionResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
