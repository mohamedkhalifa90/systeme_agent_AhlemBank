"""Approvals domain HTTP router (Phase 4.5 — Banking Administrator decisions)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Query, status

from app.api.dependencies import CurrentBankingAdmin, DbSession
from app.api.schemas import ErrorResponse
from app.banking.approvals.repository import ApprovalRepository
from app.banking.approvals.schemas import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ApprovalApproveRequest,
    ApprovalDecisionResponse,
    ApprovalDetailResponse,
    ApprovalFilterParams,
    ApprovalListResponse,
    ApprovalQueueStatus,
    ApprovalRejectRequest,
    ApprovalRequestType,
)
from app.banking.approvals.service import ApprovalService
from app.banking.audit.repository import AuditRepository

router = APIRouter(prefix="/approvals", tags=["Approvals"])

_AUTH_RESPONSES = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
}
_ITEM_RESPONSES = {
    **_AUTH_RESPONSES,
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}
_DECISION_RESPONSES = {
    **_ITEM_RESPONSES,
    status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
}


def _get_service(db: DbSession) -> ApprovalService:
    return ApprovalService(db, ApprovalRepository(db), AuditRepository(db))


@router.get(
    "",
    response_model=ApprovalListResponse,
    responses=_AUTH_RESPONSES,
)
def list_approvals(
    db: DbSession,
    _admin: CurrentBankingAdmin,
    status_filter: ApprovalQueueStatus | None = Query(default=None, alias="status"),
    request_type: ApprovalRequestType | None = Query(default=None),
    page: int = Query(default=DEFAULT_PAGE, ge=1),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
) -> ApprovalListResponse:
    """List the administrative approval queue with status/type filters."""
    filters = ApprovalFilterParams(
        status=status_filter,
        request_type=request_type,
        page=page,
        page_size=page_size,
    )
    return _get_service(db).list_approvals(filters)


@router.get(
    "/{target_id}",
    response_model=ApprovalDetailResponse,
    responses=_ITEM_RESPONSES,
)
def get_approval_target(
    target_id: uuid.UUID,
    db: DbSession,
    _admin: CurrentBankingAdmin,
) -> ApprovalDetailResponse:
    """Retrieve administrative detail for one card request or dispute target."""
    return _get_service(db).get_target(target_id)


@router.post(
    "/{target_id}/approve",
    response_model=ApprovalDecisionResponse,
    responses=_DECISION_RESPONSES,
)
def approve_approval_target(
    target_id: uuid.UUID,
    db: DbSession,
    admin: CurrentBankingAdmin,
    payload: ApprovalApproveRequest | None = None,
) -> ApprovalDecisionResponse:
    """Approve a pending card request or dispute as the authenticated admin."""
    return _get_service(db).approve(
        target_id=target_id,
        reviewer_user_id=admin.user_id,
        comment=payload.comment if payload else None,
    )


@router.post(
    "/{target_id}/reject",
    response_model=ApprovalDecisionResponse,
    responses=_DECISION_RESPONSES,
)
def reject_approval_target(
    target_id: uuid.UUID,
    payload: ApprovalRejectRequest,
    db: DbSession,
    admin: CurrentBankingAdmin,
) -> ApprovalDecisionResponse:
    """Reject a pending card request or dispute; a reason is required."""
    return _get_service(db).reject(
        target_id=target_id,
        reviewer_user_id=admin.user_id,
        comment=payload.comment,
    )
