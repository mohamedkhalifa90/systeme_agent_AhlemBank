"""SQLAlchemy 2.0 repository for Beneficiaries and Transfers.

Pure data access layer: no business decisions and no FastAPI/HTTP dependencies.
Includes row-level locking helpers (SELECT ... FOR UPDATE) for atomic execution.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.banking.accounts.models import Account
from app.banking.transactions.models import Transaction
from app.banking.transfers.models import Beneficiary, Transfer, TransferStatus


class BeneficiaryRepository:
    """Data access methods for Beneficiary records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_by_customer(self, customer_id: uuid.UUID) -> list[Beneficiary]:
        """Return all beneficiaries belonging to the given customer."""
        stmt = (
            select(Beneficiary)
            .where(Beneficiary.customer_id == customer_id)
            .order_by(Beneficiary.created_at.asc(), Beneficiary.id.asc())
        )
        return list(self._db.scalars(stmt).all())

    def get_by_id_for_customer(
        self,
        beneficiary_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Beneficiary | None:
        """Return a beneficiary only if it belongs to the given customer."""
        stmt = select(Beneficiary).where(
            Beneficiary.id == beneficiary_id,
            Beneficiary.customer_id == customer_id,
        )
        return self._db.scalar(stmt)

    def get_duplicate(
        self,
        *,
        customer_id: uuid.UUID,
        account_number: str,
        bank_name: str,
    ) -> Beneficiary | None:
        """Look up an existing beneficiary matching the customer uniqueness tuple."""
        stmt = select(Beneficiary).where(
            Beneficiary.customer_id == customer_id,
            Beneficiary.account_number == account_number,
            Beneficiary.bank_name == bank_name,
        )
        return self._db.scalar(stmt)

    def get_account_by_id(self, account_id: uuid.UUID) -> Account | None:
        """Look up an AhlemBank Account by ID (used to validate internal beneficiaries)."""
        stmt = select(Account).where(Account.id == account_id)
        return self._db.scalar(stmt)

    def has_transfers(self, beneficiary_id: uuid.UUID) -> bool:
        """Return True if any Transfer references this beneficiary."""
        stmt = (
            select(func.count())
            .select_from(Transfer)
            .where(Transfer.beneficiary_id == beneficiary_id)
        )
        return int(self._db.scalar(stmt) or 0) > 0

    def add(self, beneficiary: Beneficiary) -> Beneficiary:
        """Stage a new Beneficiary in the current session."""
        self._db.add(beneficiary)
        return beneficiary

    def delete(self, beneficiary: Beneficiary) -> None:
        """Stage deletion of a Beneficiary in the current session."""
        self._db.delete(beneficiary)


class TransferRepository:
    """Data access methods for Transfer records and atomic execution locking."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_for_customer(
        self,
        *,
        customer_id: uuid.UUID,
        source_account_id: uuid.UUID | None = None,
        beneficiary_id: uuid.UUID | None = None,
        status: TransferStatus | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[Transfer], int]:
        """Return a paginated, deterministically sorted list of customer transfers."""
        base_stmt = select(Transfer).where(Transfer.customer_id == customer_id)

        if source_account_id is not None:
            base_stmt = base_stmt.where(Transfer.source_account_id == source_account_id)
        if beneficiary_id is not None:
            base_stmt = base_stmt.where(Transfer.beneficiary_id == beneficiary_id)
        if status is not None:
            base_stmt = base_stmt.where(Transfer.status == status)

        count_stmt = select(func.count()).select_from(base_stmt.subquery())
        total = int(self._db.scalar(count_stmt) or 0)

        items_stmt = (
            base_stmt.order_by(Transfer.created_at.desc(), Transfer.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        items = list(self._db.scalars(items_stmt).all())
        return items, total

    def get_by_id_for_customer(
        self,
        transfer_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Transfer | None:
        """Return a transfer only if it belongs to the given customer."""
        stmt = select(Transfer).where(
            Transfer.id == transfer_id,
            Transfer.customer_id == customer_id,
        )
        return self._db.scalar(stmt)

    def get_by_id_for_customer_for_update(
        self,
        transfer_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Transfer | None:
        """Lock and return a transfer row for update (scoped by customer ownership)."""
        stmt = (
            select(Transfer)
            .where(
                Transfer.id == transfer_id,
                Transfer.customer_id == customer_id,
            )
            .with_for_update()
        )
        return self._db.scalar(stmt)

    def get_by_idempotency_key(self, idempotency_key: str) -> Transfer | None:
        """Look up a transfer globally by its unique idempotency key."""
        stmt = select(Transfer).where(Transfer.idempotency_key == idempotency_key)
        return self._db.scalar(stmt)

    def get_account_for_customer(
        self,
        account_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Account | None:
        """Return an account owned by the given customer."""
        stmt = select(Account).where(
            Account.id == account_id,
            Account.customer_id == customer_id,
        )
        return self._db.scalar(stmt)

    def get_account_by_id(self, account_id: uuid.UUID) -> Account | None:
        """Return an account by ID (used when validating internal destination accounts)."""
        stmt = select(Account).where(Account.id == account_id)
        return self._db.scalar(stmt)

    def lock_accounts_by_ids(
        self,
        account_ids: list[uuid.UUID],
    ) -> dict[uuid.UUID, Account]:
        """Lock account rows in ascending UUID order to prevent deadlocks."""
        unique_sorted_ids = sorted(set(account_ids))
        stmt = (
            select(Account)
            .where(Account.id.in_(unique_sorted_ids))
            .order_by(Account.id.asc())
            .with_for_update()
        )
        accounts = self._db.scalars(stmt).all()
        return {account.id: account for account in accounts}

    def get_beneficiary_for_customer(
        self,
        beneficiary_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Beneficiary | None:
        """Return a beneficiary owned by the given customer."""
        stmt = select(Beneficiary).where(
            Beneficiary.id == beneficiary_id,
            Beneficiary.customer_id == customer_id,
        )
        return self._db.scalar(stmt)

    def add_transfer(self, transfer: Transfer) -> Transfer:
        """Stage a new Transfer in the current session."""
        self._db.add(transfer)
        return transfer

    def add_transaction(self, transaction: Transaction) -> Transaction:
        """Stage a new Transaction in the current session."""
        self._db.add(transaction)
        return transaction
