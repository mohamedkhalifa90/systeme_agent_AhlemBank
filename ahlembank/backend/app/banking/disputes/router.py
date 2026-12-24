"""Disputes domain HTTP router (Phase 4.4 — customer consultation and submission)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Query, status

from app.api.dependencies import CurrentCustomerId, CurrentUser, DbSession
from app.api.schemas import ErrorResponse
from app.banking.audit.repository import AuditRepository
from app.banking.disputes.models import DisputeStatus
from app.banking.disputes.repository import DisputeRepository
from app.banking.disputes.schemas import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    DisputeCreateRequest,
    DisputeFilterParams,
    DisputeListResponse,
    DisputeResponse,
)
from app.banking.disputes.service import DisputeService

router = APIRouter(prefix="/disputes", tags=["Disputes"])

_AUTH_RESPONSES = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
}
_ITEM_RESPONSES = {
    **_AUTH_RESPONSES,
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}
_CREATE_RESPONSES = {
    **_ITEM_RESPONSES,
    status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
}


def _get_service(db: DbSession) -> DisputeService:
    return DisputeService(db, DisputeRepository(db), AuditRepository(db))


@router.get(
    "",
    response_model=DisputeListResponse,
    responses=_AUTH_RESPONSES,
)
def list_disputes(
    db: DbSession,
    customer_id: CurrentCustomerId,
    transaction_id: uuid.UUID | None = Query(default=None),
    status_filter: DisputeStatus | None = Query(default=None, alias="status"),
    page: int = Query(default=DEFAULT_PAGE, ge=1),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
) -> DisputeListResponse:
    """List paginated disputes belonging to the authenticated customer."""
    filters = DisputeFilterParams(
        transaction_id=transaction_id,
        status=status_filter,
        page=page,
        page_size=page_size,
    )
    return _get_service(db).list_disputes(customer_id, filters)


@router.get(
    "/{dispute_id}",
    response_model=DisputeResponse,
    responses=_ITEM_RESPONSES,
)
def get_dispute(
    dispute_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> DisputeResponse:
    """Retrieve a specific dispute owned by the authenticated customer."""
    return _get_service(db).get_dispute(dispute_id, customer_id)


@router.post(
    "",
    response_model=DisputeResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_CREATE_RESPONSES,
)
def create_dispute(
    payload: DisputeCreateRequest,
    db: DbSession,
    customer_id: CurrentCustomerId,
    current_user: CurrentUser,
) -> DisputeResponse:
    """Submit a transaction dispute awaiting Banking Administrator approval."""
    return _get_service(db).create_dispute(
        customer_id=customer_id,
        actor_user_id=current_user.user_id,
        payload=payload,
    )
