"""Business service layer for read-only Transactions operations.

Framework-agnostic: validates domain filter rules, raises application-level
exceptions, and returns Pydantic DTOs.
"""

from __future__ import annotations

import math
import uuid

from app.banking.transactions.repository import TransactionRepository
from app.banking.transactions.schemas import (
    MAX_PAGE_SIZE,
    TransactionFilterParams,
    TransactionListResponse,
    TransactionResponse,
)
from app.core.exceptions import NotFoundError, ValidationError


class TransactionService:
    """Read-only operations on retail customer transactions."""

    def __init__(self, repository: TransactionRepository) -> None:
        self._repository = repository

    def list_transactions(
        self,
        customer_id: uuid.UUID,
        filters: TransactionFilterParams,
    ) -> TransactionListResponse:
        """Return paginated transactions belonging to the authenticated customer."""
        if (
            filters.start_date is not None
            and filters.end_date is not None
            and filters.start_date > filters.end_date
        ):
            raise ValidationError("start_date must be less than or equal to end_date.")

        if filters.page < 1:
            raise ValidationError("page must be greater than or equal to 1.")
        if filters.page_size < 1 or filters.page_size > MAX_PAGE_SIZE:
            raise ValidationError(
                f"page_size must be between 1 and {MAX_PAGE_SIZE}."
            )

        transactions, total = self._repository.list_for_customer(
            customer_id=customer_id,
            account_id=filters.account_id,
            start_date=filters.start_date,
            end_date=filters.end_date,
            transaction_type=filters.transaction_type,
            transaction_status=filters.transaction_status,
            page=filters.page,
            page_size=filters.page_size,
        )
        total_pages = math.ceil(total / filters.page_size) if total > 0 else 0
        items = [TransactionResponse.model_validate(tx) for tx in transactions]
        return TransactionListResponse(
            items=items,
            total=total,
            page=filters.page,
            page_size=filters.page_size,
            total_pages=total_pages,
        )

    def get_transaction(
        self,
        transaction_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> TransactionResponse:
        """Return transaction details if owned by the customer, else raise NotFoundError."""
        transaction = self._repository.get_by_id_for_customer(
            transaction_id,
            customer_id,
        )
        if transaction is None:
            raise NotFoundError("Transaction not found.")
        return TransactionResponse.model_validate(transaction)
