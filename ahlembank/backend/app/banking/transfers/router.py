"""HTTP routers for Beneficiaries and Transfers (Phase 4.3)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Query, Response, status

from app.api.dependencies import CurrentCustomerId, CurrentUser, DbSession
from app.api.schemas import ErrorResponse
from app.banking.audit.repository import AuditRepository
from app.banking.transfers.models import TransferStatus
from app.banking.transfers.repository import BeneficiaryRepository, TransferRepository
from app.banking.transfers.schemas import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    BeneficiaryCreateRequest,
    BeneficiaryListResponse,
    BeneficiaryResponse,
    TransferConfirmRequest,
    TransferFilterParams,
    TransferListResponse,
    TransferPrepareRequest,
    TransferResponse,
)
from app.banking.transfers.service import BeneficiaryService, TransferService

beneficiaries_router = APIRouter(prefix="/beneficiaries", tags=["Beneficiaries"])
router = APIRouter(prefix="/transfers", tags=["Transfers"])

_AUTH_RESPONSES = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
}
_ITEM_RESPONSES = {
    **_AUTH_RESPONSES,
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}
_MUTATION_RESPONSES = {
    **_ITEM_RESPONSES,
    status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
}


def _get_beneficiary_service(db: DbSession) -> BeneficiaryService:
    return BeneficiaryService(db, BeneficiaryRepository(db), AuditRepository(db))


def _get_transfer_service(db: DbSession) -> TransferService:
    return TransferService(db, TransferRepository(db), AuditRepository(db))


# ---------------------------------------------------------------------------
# Beneficiaries endpoints (/api/v1/beneficiaries)
# ---------------------------------------------------------------------------


@beneficiaries_router.get(
    "",
    response_model=BeneficiaryListResponse,
    responses=_AUTH_RESPONSES,
)
def list_beneficiaries(
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> BeneficiaryListResponse:
    """List saved beneficiaries belonging to the authenticated customer."""
    return _get_beneficiary_service(db).list_beneficiaries(customer_id)


@beneficiaries_router.get(
    "/{beneficiary_id}",
    response_model=BeneficiaryResponse,
    responses=_ITEM_RESPONSES,
)
def get_beneficiary(
    beneficiary_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> BeneficiaryResponse:
    """Retrieve a specific beneficiary owned by the authenticated customer."""
    return _get_beneficiary_service(db).get_beneficiary(beneficiary_id, customer_id)


@beneficiaries_router.post(
    "",
    response_model=BeneficiaryResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_MUTATION_RESPONSES,
)
def create_beneficiary(
    payload: BeneficiaryCreateRequest,
    db: DbSession,
    customer_id: CurrentCustomerId,
    current_user: CurrentUser,
) -> BeneficiaryResponse:
    """Register a new internal or external beneficiary for the authenticated customer."""
    return _get_beneficiary_service(db).create_beneficiary(
        customer_id=customer_id,
        actor_user_id=current_user.user_id,
        payload=payload,
    )


@beneficiaries_router.delete(
    "/{beneficiary_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_MUTATION_RESPONSES,
)
def delete_beneficiary(
    beneficiary_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
    current_user: CurrentUser,
) -> Response:
    """Delete an unreferenced beneficiary owned by the authenticated customer."""
    _get_beneficiary_service(db).delete_beneficiary(
        beneficiary_id=beneficiary_id,
        customer_id=customer_id,
        actor_user_id=current_user.user_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Transfers endpoints (/api/v1/transfers)
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=TransferListResponse,
    responses=_AUTH_RESPONSES,
)
def list_transfers(
    db: DbSession,
    customer_id: CurrentCustomerId,
    source_account_id: uuid.UUID | None = Query(default=None),
    beneficiary_id: uuid.UUID | None = Query(default=None),
    status_filter: TransferStatus | None = Query(default=None, alias="status"),
    page: int = Query(default=DEFAULT_PAGE, ge=1),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
) -> TransferListResponse:
    """List paginated transfers belonging to the authenticated customer."""
    filters = TransferFilterParams(
        source_account_id=source_account_id,
        beneficiary_id=beneficiary_id,
        status=status_filter,
        page=page,
        page_size=page_size,
    )
    return _get_transfer_service(db).list_transfers(customer_id, filters)


@router.get(
    "/{transfer_id}",
    response_model=TransferResponse,
    responses=_ITEM_RESPONSES,
)
def get_transfer(
    transfer_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> TransferResponse:
    """Retrieve a specific transfer owned by the authenticated customer."""
    return _get_transfer_service(db).get_transfer(transfer_id, customer_id)


@router.post(
    "",
    response_model=TransferResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_MUTATION_RESPONSES,
)
def prepare_transfer(
    payload: TransferPrepareRequest,
    db: DbSession,
    customer_id: CurrentCustomerId,
    current_user: CurrentUser,
) -> TransferResponse:
    """Prepare a simulated transfer awaiting explicit client confirmation."""
    return _get_transfer_service(db).prepare_transfer(
        customer_id=customer_id,
        actor_user_id=current_user.user_id,
        payload=payload,
    )


@router.post(
    "/{transfer_id}/confirm",
    response_model=TransferResponse,
    responses=_MUTATION_RESPONSES,
)
def confirm_transfer(
    transfer_id: uuid.UUID,
    payload: TransferConfirmRequest,
    db: DbSession,
    customer_id: CurrentCustomerId,
    current_user: CurrentUser,
) -> TransferResponse:
    """Explicitly confirm and atomically execute a prepared simulated transfer."""
    return _get_transfer_service(db).confirm_and_execute_transfer(
        transfer_id=transfer_id,
        customer_id=customer_id,
        actor_user_id=current_user.user_id,
        confirmation=payload,
    )


@router.post(
    "/{transfer_id}/cancel",
    response_model=TransferResponse,
    responses=_MUTATION_RESPONSES,
)
def cancel_transfer(
    transfer_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
    current_user: CurrentUser,
) -> TransferResponse:
    """Cancel a transfer before execution."""
    return _get_transfer_service(db).cancel_transfer(
        transfer_id=transfer_id,
        customer_id=customer_id,
        actor_user_id=current_user.user_id,
    )
