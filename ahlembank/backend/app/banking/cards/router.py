"""Cards domain HTTP router (Phase 4.4 — customer consultation and requests)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, status

from app.api.dependencies import CurrentCustomerId, CurrentUser, DbSession
from app.api.schemas import ErrorResponse
from app.banking.audit.repository import AuditRepository
from app.banking.cards.repository import CardRepository
from app.banking.cards.schemas import (
    CardListResponse,
    CardRequestCreateRequest,
    CardRequestResponse,
    CardResponse,
)
from app.banking.cards.service import CardService

router = APIRouter(prefix="/cards", tags=["Cards"])

_AUTH_RESPONSES = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
}
_ITEM_RESPONSES = {
    **_AUTH_RESPONSES,
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}
_REQUEST_RESPONSES = {
    **_ITEM_RESPONSES,
    status.HTTP_409_CONFLICT: {"model": ErrorResponse},
    status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
}


def _get_service(db: DbSession) -> CardService:
    return CardService(db, CardRepository(db), AuditRepository(db))


@router.get(
    "",
    response_model=CardListResponse,
    responses=_AUTH_RESPONSES,
)
def list_cards(
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> CardListResponse:
    """List masked cards belonging to the authenticated customer."""
    return _get_service(db).list_cards(customer_id)


@router.get(
    "/{card_id}",
    response_model=CardResponse,
    responses=_ITEM_RESPONSES,
)
def get_card(
    card_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> CardResponse:
    """Retrieve a specific masked card owned by the authenticated customer."""
    return _get_service(db).get_card(card_id, customer_id)


@router.post(
    "/{card_id}/requests",
    response_model=CardRequestResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_REQUEST_RESPONSES,
)
def create_card_request(
    card_id: uuid.UUID,
    payload: CardRequestCreateRequest,
    db: DbSession,
    customer_id: CurrentCustomerId,
    current_user: CurrentUser,
) -> CardRequestResponse:
    """Submit a block or unblock request awaiting Banking Administrator approval."""
    return _get_service(db).create_card_request(
        card_id=card_id,
        customer_id=customer_id,
        actor_user_id=current_user.user_id,
        payload=payload,
    )
