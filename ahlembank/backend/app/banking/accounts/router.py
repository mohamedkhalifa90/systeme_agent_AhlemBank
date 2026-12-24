"""Accounts domain HTTP router (read-only endpoints, Phase 4.2)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, status

from app.api.dependencies import CurrentCustomerId, DbSession
from app.api.schemas import ErrorResponse
from app.banking.accounts.repository import AccountRepository
from app.banking.accounts.schemas import (
    AccountBalanceResponse,
    AccountDetailResponse,
    AccountListResponse,
)
from app.banking.accounts.service import AccountService

router = APIRouter(prefix="/accounts", tags=["Accounts"])

_AUTH_RESPONSES = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
}
_ACCOUNT_RESPONSES = {
    **_AUTH_RESPONSES,
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}


def _get_service(db: DbSession) -> AccountService:
    return AccountService(AccountRepository(db))


@router.get(
    "",
    response_model=AccountListResponse,
    responses=_AUTH_RESPONSES,
)
def list_accounts(
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> AccountListResponse:
    """List accounts belonging to the authenticated retail customer."""
    return _get_service(db).list_accounts(customer_id)


@router.get(
    "/{account_id}",
    response_model=AccountDetailResponse,
    responses=_ACCOUNT_RESPONSES,
)
def get_account_details(
    account_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> AccountDetailResponse:
    """Return details for a specific account owned by the authenticated customer."""
    return _get_service(db).get_account(account_id, customer_id)


@router.get(
    "/{account_id}/balance",
    response_model=AccountBalanceResponse,
    responses=_ACCOUNT_RESPONSES,
)
def get_account_balance(
    account_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> AccountBalanceResponse:
    """Return the current balance and currency for an account owned by the customer."""
    return _get_service(db).get_account_balance(account_id, customer_id)
