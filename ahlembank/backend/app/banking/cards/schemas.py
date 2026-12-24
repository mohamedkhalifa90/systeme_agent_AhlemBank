"""Pydantic schemas for the Cards domain."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.api.schemas import ApiSchema
from app.banking.cards.models import (
    CardRequestStatus,
    CardRequestType,
    CardStatus,
    CardType,
)


class CardResponse(ApiSchema):
    """Masked representation of a customer's payment card (never exposes PAN/CVV)."""

    id: uuid.UUID
    account_id: uuid.UUID
    masked_number: str
    card_type: CardType
    expiration_month: int
    expiration_year: int
    status: CardStatus
    created_at: datetime
    updated_at: datetime


class CardListResponse(ApiSchema):
    """List wrapper for a customer's cards."""

    items: list[CardResponse]
    total: int


class CardRequestCreateRequest(BaseModel):
    """Customer request to block or unblock a card (awaits admin approval)."""

    request_type: CardRequestType
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def strip_and_require_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("reason must not be blank.")
        return stripped


class CardRequestResponse(ApiSchema):
    """Public representation of a persisted CardRequest."""

    id: uuid.UUID
    card_id: uuid.UUID
    request_type: CardRequestType
    reason: str
    status: CardRequestStatus
    processed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
