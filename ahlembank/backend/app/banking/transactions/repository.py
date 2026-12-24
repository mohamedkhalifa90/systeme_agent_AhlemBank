"""SQLAlchemy 2.0 repository for read-only Transactions queries.

Pure data access layer: no business rules and no FastAPI/HTTP dependencies.
Ownership scoping is always enforced directly in SQL via a JOIN to Account.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.banking.accounts.models import Account
from app.banking.transactions.models import (
    Transaction,
    TransactionStatus,
    TransactionType,
)


class TransactionRepository:
    """Data access methods for Transaction records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_for_customer(
        self,
        *,
        customer_id: uuid.UUID,
        account_id: uuid.UUID | None = None,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        transaction_type: TransactionType | None = None,
        transaction_status: TransactionStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Transaction], int]:
        """Return a paginated, deterministically sorted page of customer transactions."""
        base_stmt = (
            select(Transaction)
            .join(Account, Transaction.account_id == Account.id)
            .where(Account.customer_id == customer_id)
        )

        if account_id is not None:
            base_stmt = base_stmt.where(Transaction.account_id == account_id)
        if start_date is not None:
            base_stmt = base_stmt.where(Transaction.transaction_date >= start_date)
        if end_date is not None:
            base_stmt = base_stmt.where(Transaction.transaction_date <= end_date)
        if transaction_type is not None:
            base_stmt = base_stmt.where(Transaction.transaction_type == transaction_type)
        if transaction_status is not None:
            base_stmt = base_stmt.where(Transaction.status == transaction_status)

        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = int(self._db.scalar(count_stmt) or 0)

        items_stmt = (
            base_stmt.order_by(
                Transaction.transaction_date.desc(),
                Transaction.created_at.desc(),
                Transaction.id.desc(),
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        items = list(self._db.scalars(items_stmt).all())
        return items, total

    def get_by_id_for_customer(
        self,
        transaction_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Transaction | None:
        """Return a transaction only if its account belongs to the given customer."""
        stmt = (
            select(Transaction)
            .join(Account, Transaction.account_id == Account.id)
            .where(
                Transaction.id == transaction_id,
                Account.customer_id == customer_id,
            )
        )
        return self._db.scalar(stmt)
