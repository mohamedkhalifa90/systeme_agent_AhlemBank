"""Transactions domain HTTP router (read-only endpoints, Phase 4.2)."""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, Query, status

from app.api.dependencies import CurrentCustomerId, DbSession
from app.api.schemas import ErrorResponse
from app.banking.transactions.models import TransactionStatus, TransactionType
from app.banking.transactions.repository import TransactionRepository
from app.banking.transactions.schemas import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    TransactionFilterParams,
    TransactionListResponse,
    TransactionResponse,
)
from app.banking.transactions.service import TransactionService

router = APIRouter(prefix="/transactions", tags=["Transactions"])

_AUTH_RESPONSES = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
}
_LIST_RESPONSES = {
    **_AUTH_RESPONSES,
    status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
}
_DETAIL_RESPONSES = {
    **_AUTH_RESPONSES,
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}


def _get_service(db: DbSession) -> TransactionService:
    return TransactionService(TransactionRepository(db))


@router.get(
    "",
    response_model=TransactionListResponse,
    responses=_LIST_RESPONSES,
)
def list_transactions(
    db: DbSession,
    customer_id: CurrentCustomerId,
    account_id: uuid.UUID | None = Query(default=None),
    start_date: datetime | None = Query(default=None),
    end_date: datetime | None = Query(default=None),
    transaction_type: TransactionType | None = Query(default=None),
    transaction_status: TransactionStatus | None = Query(default=None),
    page: int = Query(default=DEFAULT_PAGE, ge=1),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
) -> TransactionListResponse:
    """List paginated transactions belonging to the authenticated customer's accounts."""
    filters = TransactionFilterParams(
        account_id=account_id,
        start_date=start_date,
        end_date=end_date,
        transaction_type=transaction_type,
        transaction_status=transaction_status,
        page=page,
        page_size=page_size,
    )
    return _get_service(db).list_transactions(customer_id, filters)


@router.get(
    "/{transaction_id}",
    response_model=TransactionResponse,
    responses=_DETAIL_RESPONSES,
)
def get_transaction_details(
    transaction_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> TransactionResponse:
    """Return details for a specific transaction owned by the authenticated customer."""
    return _get_service(db).get_transaction(transaction_id, customer_id)
