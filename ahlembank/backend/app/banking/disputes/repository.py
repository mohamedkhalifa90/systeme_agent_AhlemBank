"""SQLAlchemy 2.0 repository for Disputes.

Pure data access layer: no business rules and no FastAPI/HTTP dependencies.
Ownership scoping is always enforced directly in SQL queries.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.banking.accounts.models import Account
from app.banking.disputes.models import Dispute, DisputeStatus
from app.banking.transactions.models import Transaction

ACTIVE_DISPUTE_STATUSES: tuple[DisputeStatus, ...] = (
    DisputeStatus.DRAFT,
    DisputeStatus.PENDING_ADMIN_APPROVAL,
    DisputeStatus.APPROVED,
    DisputeStatus.REGISTERED,
)


class DisputeRepository:
    """Data access methods for Dispute records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_for_customer(
        self,
        *,
        customer_id: uuid.UUID,
        transaction_id: uuid.UUID | None = None,
        status: DisputeStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Dispute], int]:
        """Return a paginated, deterministically sorted list of customer disputes."""
        base_stmt = select(Dispute).where(Dispute.customer_id == customer_id)

        if transaction_id is not None:
            base_stmt = base_stmt.where(Dispute.transaction_id == transaction_id)
        if status is not None:
            base_stmt = base_stmt.where(Dispute.status == status)

        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = int(self._db.scalar(count_stmt) or 0)

        items_stmt = (
            base_stmt.order_by(Dispute.created_at.desc(), Dispute.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        items = list(self._db.scalars(items_stmt).all())
        return items, total

    def get_by_id_for_customer(
        self,
        dispute_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Dispute | None:
        """Return a dispute only if it belongs to the given customer."""
        stmt = select(Dispute).where(
            Dispute.id == dispute_id,
            Dispute.customer_id == customer_id,
        )
        return self._db.scalar(stmt)

    def get_transaction_for_customer_for_update(
        self,
        transaction_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Transaction | None:
        """Lock and return a customer-owned transaction for safe dispute creation."""
        stmt = (
            select(Transaction)
            .join(Account, Transaction.account_id == Account.id)
            .where(
                Transaction.id == transaction_id,
                Account.customer_id == customer_id,
            )
            .with_for_update(of=Transaction)
        )
        return self._db.scalar(stmt)

    def has_active_dispute_for_transaction(self, transaction_id: uuid.UUID) -> bool:
        """Return True if an active or registered dispute already exists for the transaction."""
        stmt = (
            select(func.count())
            .select_from(Dispute)
            .where(
                Dispute.transaction_id == transaction_id,
                Dispute.status.in_(ACTIVE_DISPUTE_STATUSES),
            )
        )
        return int(self._db.scalar(stmt) or 0) > 0

    def add(self, dispute: Dispute) -> Dispute:
        """Stage a new Dispute in the current session."""
        self._db.add(dispute)
        return dispute
