"""Pydantic schemas for the Accounts domain (read-only API)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from app.api.schemas import ApiSchema
from app.banking.accounts.models import AccountStatus, AccountType


class AccountSummaryResponse(ApiSchema):
    """Public summary representation of a retail bank account."""

    id: uuid.UUID
    account_number: str
    account_type: AccountType
    currency: str
    balance: Decimal
    status: AccountStatus
    created_at: datetime
    updated_at: datetime


class AccountDetailResponse(AccountSummaryResponse):
    """Detailed representation of a retail bank account owned by the caller."""

    allow_overdraft: bool
    overdraft_limit: Decimal


class AccountBalanceResponse(ApiSchema):
    """Balance and currency response for a specific account."""

    account_id: uuid.UUID
    balance: Decimal
    currency: str
    status: AccountStatus


class AccountListResponse(ApiSchema):
    """List wrapper for a customer's accounts."""

    items: list[AccountSummaryResponse]
    total: int
