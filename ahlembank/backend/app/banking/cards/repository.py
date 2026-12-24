"""SQLAlchemy 2.0 repository for Cards and CardRequests.

Pure data access layer: no business rules and no FastAPI/HTTP dependencies.
Ownership scoping is always enforced directly in SQL queries.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.banking.accounts.models import Account
from app.banking.cards.models import Card, CardRequest, CardRequestStatus

OPEN_CARD_REQUEST_STATUSES: tuple[CardRequestStatus, ...] = (
    CardRequestStatus.REQUESTED,
    CardRequestStatus.PENDING_ADMIN_APPROVAL,
    CardRequestStatus.APPROVED,
)


class CardRepository:
    """Data access methods for Card and CardRequest records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_by_customer(self, customer_id: uuid.UUID) -> list[Card]:
        """Return all cards belonging to accounts owned by the given customer."""
        stmt = (
            select(Card)
            .join(Account, Card.account_id == Account.id)
            .where(Account.customer_id == customer_id)
            .order_by(Card.created_at.asc(), Card.id.asc())
        )
        return list(self._db.scalars(stmt).all())

    def get_by_id_for_customer(
        self,
        card_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Card | None:
        """Return a card only if its linked account belongs to the given customer."""
        stmt = (
            select(Card)
            .join(Account, Card.account_id == Account.id)
            .where(
                Card.id == card_id,
                Account.customer_id == customer_id,
            )
        )
        return self._db.scalar(stmt)

    def get_by_id_for_customer_for_update(
        self,
        card_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Card | None:
        """Lock and return a customer-owned card row for concurrent request safety."""
        stmt = (
            select(Card)
            .join(Account, Card.account_id == Account.id)
            .where(
                Card.id == card_id,
                Account.customer_id == customer_id,
            )
            .with_for_update(of=Card)
        )
        return self._db.scalar(stmt)

    def has_open_request(self, card_id: uuid.UUID) -> bool:
        """Return True if an open/pending/approved request already exists for the card."""
        stmt = (
            select(func.count())
            .select_from(CardRequest)
            .where(
                CardRequest.card_id == card_id,
                CardRequest.status.in_(OPEN_CARD_REQUEST_STATUSES),
            )
        )
        return int(self._db.scalar(stmt) or 0) > 0

    def add_request(self, card_request: CardRequest) -> CardRequest:
        """Stage a new CardRequest in the current session."""
        self._db.add(card_request)
        return card_request
