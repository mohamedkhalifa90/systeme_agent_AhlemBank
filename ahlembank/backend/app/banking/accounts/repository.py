"""SQLAlchemy 2.0 repository for read-only Accounts queries.

Pure data access layer: no business rules and no FastAPI/HTTP dependencies.
Ownership scoping is always enforced directly in SQL WHERE clauses.
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.banking.accounts.models import Account


class AccountRepository:
    """Data access methods for Account records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_by_customer(self, customer_id: uuid.UUID) -> list[Account]:
        """Return all accounts belonging to the given customer, deterministically ordered."""
        stmt = (
            select(Account)
            .where(Account.customer_id == customer_id)
            .order_by(Account.created_at.asc(), Account.id.asc())
        )
        return list(self._db.scalars(stmt).all())

    def get_by_id_for_customer(
        self,
        account_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Account | None:
        """Return a specific account only if it belongs to the given customer."""
        stmt = select(Account).where(
            Account.id == account_id,
            Account.customer_id == customer_id,
        )
        return self._db.scalar(stmt)
