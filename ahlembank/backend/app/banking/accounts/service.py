"""Business service layer for read-only Accounts operations.

Framework-agnostic: raises application-level exceptions and returns Pydantic DTOs.
"""

from __future__ import annotations

import uuid

from app.banking.accounts.repository import AccountRepository
from app.banking.accounts.schemas import (
    AccountBalanceResponse,
    AccountDetailResponse,
    AccountListResponse,
    AccountSummaryResponse,
)
from app.core.exceptions import NotFoundError


class AccountService:
    """Read-only operations on retail customer accounts."""

    def __init__(self, repository: AccountRepository) -> None:
        self._repository = repository

    def list_accounts(self, customer_id: uuid.UUID) -> AccountListResponse:
        """Return all accounts owned by the authenticated customer."""
        accounts = self._repository.list_by_customer(customer_id)
        items = [AccountSummaryResponse.model_validate(account) for account in accounts]
        return AccountListResponse(items=items, total=len(items))

    def get_account(
        self,
        account_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> AccountDetailResponse:
        """Return account details if owned by the customer, else raise NotFoundError."""
        account = self._repository.get_by_id_for_customer(account_id, customer_id)
        if account is None:
            raise NotFoundError("Account not found.")
        return AccountDetailResponse.model_validate(account)

    def get_account_balance(
        self,
        account_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> AccountBalanceResponse:
        """Return balance and currency for an account owned by the customer."""
        account = self._repository.get_by_id_for_customer(account_id, customer_id)
        if account is None:
            raise NotFoundError("Account not found.")
        return AccountBalanceResponse(
            account_id=account.id,
            balance=account.balance,
            currency=account.currency,
            status=account.status,
        )
