"""Business service layer for customer Cards consultation and requests.

Framework-agnostic: never executes block/unblock directly (reserved for Phase 4.5
administrative approval workflow).
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.banking.audit.repository import AuditRepository
from app.banking.cards.models import (
    CardRequest,
    CardRequestStatus,
    CardRequestType,
    CardStatus,
)
from app.banking.cards.repository import CardRepository
from app.banking.cards.schemas import (
    CardListResponse,
    CardRequestCreateRequest,
    CardRequestResponse,
    CardResponse,
)
from app.core.exceptions import ConflictError, NotFoundError


class CardService:
    """Customer card consultation and block/unblock request submission."""

    def __init__(
        self,
        db: Session,
        repository: CardRepository,
        audit_repository: AuditRepository,
    ) -> None:
        self._db = db
        self._repository = repository
        self._audit = audit_repository

    def list_cards(self, customer_id: uuid.UUID) -> CardListResponse:
        """Return all masked cards belonging to the authenticated customer."""
        cards = self._repository.list_by_customer(customer_id)
        items = [CardResponse.model_validate(card) for card in cards]
        return CardListResponse(items=items, total=len(items))

    def get_card(
        self,
        card_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> CardResponse:
        """Return a masked card if owned by the customer, else raise NotFoundError."""
        card = self._repository.get_by_id_for_customer(card_id, customer_id)
        if card is None:
            raise NotFoundError("Card not found.")
        return CardResponse.model_validate(card)

    def create_card_request(
        self,
        *,
        card_id: uuid.UUID,
        customer_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        payload: CardRequestCreateRequest,
    ) -> CardRequestResponse:
        """Persist a BLOCK or UNBLOCK request awaiting administrative approval.

        Does NOT modify the card's status (execution happens in Phase 4.5 after approval).
        """
        try:
            card = self._repository.get_by_id_for_customer_for_update(
                card_id,
                customer_id,
            )
            if card is None:
                raise NotFoundError("Card not found.")

            # Only one pending request per card — checked before status rules
            # so a pending BLOCK on an ACTIVE card correctly blocks a
            # subsequent UNBLOCK (and vice versa) with a pending conflict.
            if self._repository.has_open_request(card.id):
                raise ConflictError(
                    "A pending card request already exists for this card."
                )

            if (
                payload.request_type == CardRequestType.BLOCK
                and card.status == CardStatus.BLOCKED
            ):
                raise ConflictError("Card is already blocked.")

            if (
                payload.request_type == CardRequestType.UNBLOCK
                and card.status == CardStatus.ACTIVE
            ):
                raise ConflictError("Card is already active.")

            card_request = CardRequest(
                card_id=card.id,
                customer_id=customer_id,
                request_type=payload.request_type,
                reason=payload.reason,
                status=CardRequestStatus.PENDING_ADMIN_APPROVAL,
            )
            self._repository.add_request(card_request)
            self._db.flush()

            self._audit.record(
                actor_user_id=actor_user_id,
                action="CARD_REQUEST_CREATED",
                entity_type="card_request",
                entity_id=str(card_request.id),
                details={
                    "card_id": str(card.id),
                    "request_type": card_request.request_type.value,
                    "status": card_request.status.value,
                },
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        self._db.refresh(card_request)
        return CardRequestResponse.model_validate(card_request)
