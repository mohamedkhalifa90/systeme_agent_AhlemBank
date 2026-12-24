"""Pydantic schemas for the Beneficiaries & Transfers domain."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field, field_validator

from app.api.schemas import ApiSchema
from app.banking.transfers.models import TransferStatus

DEFAULT_PAGE = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class BeneficiaryCreateRequest(BaseModel):
    """Payload to register a new transfer beneficiary."""

    name: str = Field(min_length=1, max_length=150)
    bank_name: str = Field(min_length=1, max_length=150)
    account_number: str = Field(min_length=1, max_length=34)
    is_internal: bool = False
    internal_account_id: uuid.UUID | None = None

    @field_validator("name", "bank_name", "account_number")
    @classmethod
    def strip_and_require_non_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must not be blank.")
        return stripped


class BeneficiaryResponse(ApiSchema):
    """Public representation of a customer's saved beneficiary."""

    id: uuid.UUID
    name: str
    bank_name: str
    account_number: str
    is_internal: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime


class BeneficiaryListResponse(ApiSchema):
    """List wrapper for a customer's beneficiaries."""

    items: list[BeneficiaryResponse]
    total: int


class TransferPrepareRequest(BaseModel):
    """Payload to prepare a simulated bank transfer (does NOT execute it)."""

    source_account_id: uuid.UUID
    beneficiary_id: uuid.UUID
    amount: Decimal = Field(gt=Decimal("0"), max_digits=18, decimal_places=2)
    currency: str = Field(default="TND", min_length=3, max_length=3)
    description: str | None = Field(default=None, max_length=500)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        upper = value.strip().upper()
        if len(upper) != 3 or not upper.isalpha():
            raise ValueError("currency must be a 3-letter ISO-4217 code.")
        return upper

    @field_validator("description", "idempotency_key")
    @classmethod
    def strip_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class TransferConfirmRequest(BaseModel):
    """Explicit client confirmation bound to the exact prepared transfer details."""

    confirmation_version: int = Field(ge=1)
    source_account_id: uuid.UUID
    beneficiary_id: uuid.UUID
    amount: Decimal = Field(gt=Decimal("0"), max_digits=18, decimal_places=2)
    currency: str = Field(min_length=3, max_length=3)

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        upper = value.strip().upper()
        if len(upper) != 3 or not upper.isalpha():
            raise ValueError("currency must be a 3-letter ISO-4217 code.")
        return upper


class TransferFilterParams(BaseModel):
    """Validated filtering and pagination parameters for listing transfers."""

    source_account_id: uuid.UUID | None = None
    beneficiary_id: uuid.UUID | None = None
    status: TransferStatus | None = None
    page: int = Field(default=DEFAULT_PAGE, ge=1)
    page_size: int = Field(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE)


class TransferResponse(ApiSchema):
    """Public representation of a simulated bank transfer."""

    id: uuid.UUID
    source_account_id: uuid.UUID
    beneficiary_id: uuid.UUID
    amount: Decimal
    currency: str
    description: str | None = None
    status: TransferStatus
    idempotency_key: str
    confirmation_version: int
    confirmed_at: datetime | None = None
    expires_at: datetime | None = None
    executed_at: datetime | None = None
    failure_reason: str | None = None
    beneficiary_snapshot_name: str
    beneficiary_snapshot_bank_name: str
    beneficiary_snapshot_account_number: str
    beneficiary_snapshot_is_internal: bool
    created_at: datetime
    updated_at: datetime


class TransferListResponse(ApiSchema):
    """Paginated response wrapper for customer transfers."""

    items: list[TransferResponse]
    total: int
    page: int
    page_size: int
    total_pages: int
