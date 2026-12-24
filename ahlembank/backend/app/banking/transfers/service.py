"""Business service layer for Beneficiaries and simulated Transfers.

Framework-agnostic: raises application-level exceptions, enforces ownership,
lifecycle state machine, atomic SQLAlchemy transactions, row-level locking,
idempotency, and append-only AuditLog recording.
"""

from __future__ import annotations

import math
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.banking.accounts.models import AccountStatus
from app.banking.audit.repository import AuditRepository
from app.banking.transactions.models import (
    Transaction,
    TransactionDirection,
    TransactionStatus,
    TransactionType,
)
from app.banking.transfers.models import Beneficiary, Transfer, TransferStatus
from app.banking.transfers.repository import BeneficiaryRepository, TransferRepository
from app.banking.transfers.schemas import (
    BeneficiaryCreateRequest,
    BeneficiaryListResponse,
    BeneficiaryResponse,
    TransferConfirmRequest,
    TransferFilterParams,
    TransferListResponse,
    TransferPrepareRequest,
    TransferResponse,
)
from app.banking.transfers.verification import (
    mask_account_number,
    validate_transfer_transition,
    verify_confirmation_binding,
    verify_sufficient_balance,
)
from app.core.constants import TRANSFER_CONFIRMATION_TTL_MINUTES
from app.core.exceptions import ConflictError, NotFoundError, ValidationError


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class BeneficiaryService:
    """Manage customer-owned transfer beneficiaries."""

    def __init__(
        self,
        db: Session,
        repository: BeneficiaryRepository,
        audit_repository: AuditRepository,
    ) -> None:
        self._db = db
        self._repository = repository
        self._audit = audit_repository

    def list_beneficiaries(self, customer_id: uuid.UUID) -> BeneficiaryListResponse:
        """Return all beneficiaries owned by the authenticated customer."""
        beneficiaries = self._repository.list_by_customer(customer_id)
        items = [BeneficiaryResponse.model_validate(b) for b in beneficiaries]
        return BeneficiaryListResponse(items=items, total=len(items))

    def get_beneficiary(
        self,
        beneficiary_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> BeneficiaryResponse:
        """Return beneficiary details if owned by the customer, else raise NotFoundError."""
        beneficiary = self._repository.get_by_id_for_customer(
            beneficiary_id,
            customer_id,
        )
        if beneficiary is None:
            raise NotFoundError("Beneficiary not found.")
        return BeneficiaryResponse.model_validate(beneficiary)

    def create_beneficiary(
        self,
        *,
        customer_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        payload: BeneficiaryCreateRequest,
    ) -> BeneficiaryResponse:
        """Validate and persist a new internal or external beneficiary."""
        if not payload.is_internal and payload.internal_account_id is not None:
            raise ValidationError(
                "External beneficiary cannot reference an internal account."
            )

        if payload.is_internal:
            if payload.internal_account_id is None:
                raise ValidationError(
                    "internal_account_id is required for internal beneficiaries."
                )
            internal_account = self._repository.get_account_by_id(
                payload.internal_account_id
            )
            if (
                internal_account is None
                or internal_account.status != AccountStatus.ACTIVE
                or internal_account.account_number != payload.account_number
            ):
                raise ValidationError(
                    "Internal beneficiary account is invalid or inactive."
                )

        existing = self._repository.get_duplicate(
            customer_id=customer_id,
            account_number=payload.account_number,
            bank_name=payload.bank_name,
        )
        if existing is not None:
            raise ConflictError("Beneficiary already exists for this customer.")

        beneficiary = Beneficiary(
            customer_id=customer_id,
            name=payload.name,
            bank_name=payload.bank_name,
            account_number=payload.account_number,
            is_internal=payload.is_internal,
            internal_account_id=payload.internal_account_id,
            is_active=True,
        )
        self._repository.add(beneficiary)
        try:
            self._db.flush()
            self._audit.record(
                actor_user_id=actor_user_id,
                action="BENEFICIARY_CREATED",
                entity_type="beneficiary",
                entity_id=str(beneficiary.id),
                details={
                    "bank_name": beneficiary.bank_name,
                    "account_masked": mask_account_number(beneficiary.account_number),
                    "is_internal": beneficiary.is_internal,
                },
            )
            self._db.commit()
        except IntegrityError as exc:
            self._db.rollback()
            raise ConflictError("Beneficiary already exists for this customer.") from exc
        except Exception:
            self._db.rollback()
            raise

        self._db.refresh(beneficiary)
        return BeneficiaryResponse.model_validate(beneficiary)

    def delete_beneficiary(
        self,
        *,
        beneficiary_id: uuid.UUID,
        customer_id: uuid.UUID,
        actor_user_id: uuid.UUID,
    ) -> None:
        """Delete a beneficiary if owned by the customer and not referenced by transfers."""
        beneficiary = self._repository.get_by_id_for_customer(
            beneficiary_id,
            customer_id,
        )
        if beneficiary is None:
            raise NotFoundError("Beneficiary not found.")

        if self._repository.has_transfers(beneficiary.id):
            raise ConflictError(
                "Beneficiary cannot be deleted because it is referenced by existing transfers."
            )

        details = {
            "bank_name": beneficiary.bank_name,
            "account_masked": mask_account_number(beneficiary.account_number),
            "is_internal": beneficiary.is_internal,
        }
        try:
            self._repository.delete(beneficiary)
            self._audit.record(
                actor_user_id=actor_user_id,
                action="BENEFICIARY_DELETED",
                entity_type="beneficiary",
                entity_id=str(beneficiary_id),
                details=details,
            )
            self._db.commit()
        except IntegrityError as exc:
            self._db.rollback()
            raise ConflictError(
                "Beneficiary cannot be deleted because it is referenced by existing transfers."
            ) from exc
        except Exception:
            self._db.rollback()
            raise


class TransferService:
    """Prepare, confirm, atomically execute, and cancel simulated bank transfers."""

    def __init__(
        self,
        db: Session,
        repository: TransferRepository,
        audit_repository: AuditRepository,
    ) -> None:
        self._db = db
        self._repository = repository
        self._audit = audit_repository

    def list_transfers(
        self,
        customer_id: uuid.UUID,
        filters: TransferFilterParams,
    ) -> TransferListResponse:
        """Return paginated transfers owned by the authenticated customer."""
        transfers, total = self._repository.list_for_customer(
            customer_id=customer_id,
            source_account_id=filters.source_account_id,
            beneficiary_id=filters.beneficiary_id,
            status=filters.status,
            page=filters.page,
            page_size=filters.page_size,
        )
        total_pages = math.ceil(total / filters.page_size) if total > 0 else 0
        items = [TransferResponse.model_validate(t) for t in transfers]
        return TransferListResponse(
            items=items,
            total=total,
            page=filters.page,
            page_size=filters.page_size,
            total_pages=total_pages,
        )

    def get_transfer(
        self,
        transfer_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> TransferResponse:
        """Return transfer details if owned by the customer, else raise NotFoundError."""
        transfer = self._repository.get_by_id_for_customer(transfer_id, customer_id)
        if transfer is None:
            raise NotFoundError("Transfer not found.")
        return TransferResponse.model_validate(transfer)

    def prepare_transfer(
        self,
        *,
        customer_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        payload: TransferPrepareRequest,
    ) -> TransferResponse:
        """Prepare a transfer in PENDING_CLIENT_CONFIRMATION without moving funds."""
        idempotency_key = payload.idempotency_key or f"trf-{uuid.uuid4()}"

        # Idempotency replay check for caller-supplied keys
        if payload.idempotency_key is not None:
            existing = self._repository.get_by_idempotency_key(payload.idempotency_key)
            if existing is not None:
                if existing.customer_id != customer_id:
                    raise ConflictError("Idempotency key is already in use.")
                return TransferResponse.model_validate(existing)

        source_account = self._repository.get_account_for_customer(
            payload.source_account_id,
            customer_id,
        )
        if source_account is None:
            raise NotFoundError("Source account not found.")
        if source_account.status != AccountStatus.ACTIVE:
            raise ValidationError("Source account is not active.")
        if source_account.currency != payload.currency:
            raise ValidationError("Transfer currency does not match source account currency.")

        beneficiary = self._repository.get_beneficiary_for_customer(
            payload.beneficiary_id,
            customer_id,
        )
        if beneficiary is None:
            raise NotFoundError("Beneficiary not found.")
        if not beneficiary.is_active:
            raise ValidationError("Beneficiary is not active.")

        if beneficiary.is_internal:
            if beneficiary.internal_account_id is None:
                raise ValidationError("Internal beneficiary account reference is missing.")
            if beneficiary.internal_account_id == source_account.id:
                raise ValidationError("Source and destination accounts must be different.")
            dest_account = self._repository.get_account_by_id(beneficiary.internal_account_id)
            if dest_account is None or dest_account.status != AccountStatus.ACTIVE:
                raise ValidationError("Destination internal account is invalid or inactive.")
            if dest_account.currency != payload.currency:
                raise ValidationError(
                    "Transfer currency does not match destination account currency."
                )

        verify_sufficient_balance(source_account, payload.amount)

        now = _utc_now()
        transfer = Transfer(
            customer_id=customer_id,
            source_account_id=source_account.id,
            beneficiary_id=beneficiary.id,
            amount=payload.amount,
            currency=payload.currency,
            description=payload.description,
            status=TransferStatus.PENDING_CLIENT_CONFIRMATION,
            idempotency_key=idempotency_key,
            confirmation_version=1,
            expires_at=now + timedelta(minutes=TRANSFER_CONFIRMATION_TTL_MINUTES),
            beneficiary_snapshot_name=beneficiary.name,
            beneficiary_snapshot_bank_name=beneficiary.bank_name,
            beneficiary_snapshot_account_number=beneficiary.account_number,
            beneficiary_snapshot_is_internal=beneficiary.is_internal,
        )
        self._repository.add_transfer(transfer)
        try:
            self._db.flush()
            self._audit.record(
                actor_user_id=actor_user_id,
                action="TRANSFER_PREPARED",
                entity_type="transfer",
                entity_id=str(transfer.id),
                details={
                    "amount": str(transfer.amount),
                    "currency": transfer.currency,
                    "is_internal": transfer.beneficiary_snapshot_is_internal,
                    "confirmation_version": transfer.confirmation_version,
                },
            )
            self._db.commit()
        except IntegrityError as exc:
            self._db.rollback()
            raise ConflictError("Could not prepare transfer due to a conflict.") from exc
        except Exception:
            self._db.rollback()
            raise

        self._db.refresh(transfer)
        return TransferResponse.model_validate(transfer)

    def confirm_and_execute_transfer(
        self,
        *,
        transfer_id: uuid.UUID,
        customer_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        confirmation: TransferConfirmRequest,
    ) -> TransferResponse:
        """Explicitly confirm and atomically execute a prepared simulated transfer."""
        now = _utc_now()
        try:
            # 1. Lock transfer row (ownership enforced directly in SQL)
            transfer = self._repository.get_by_id_for_customer_for_update(
                transfer_id,
                customer_id,
            )
            if transfer is None:
                raise NotFoundError("Transfer not found.")

            # 2. Confirm exact binding to the prepared transfer details
            verify_confirmation_binding(transfer, confirmation)

            # 3. Strict idempotency: already executed transfer never runs twice
            if transfer.status == TransferStatus.EXECUTED:
                response = TransferResponse.model_validate(transfer)
                self._db.rollback()
                return response

            # 4. Enforce valid lifecycle transition into CONFIRMED
            validate_transfer_transition(transfer.status, TransferStatus.CONFIRMED)

            # 5. Enforce confirmation window expiration
            if transfer.expires_at is not None and transfer.expires_at <= now:
                validate_transfer_transition(transfer.status, TransferStatus.EXPIRED)
                transfer.status = TransferStatus.EXPIRED
                self._audit.record(
                    actor_user_id=actor_user_id,
                    action="TRANSFER_EXPIRED",
                    entity_type="transfer",
                    entity_id=str(transfer.id),
                    details={"status": TransferStatus.EXPIRED.value},
                )
                self._db.commit()
                raise ConflictError("Transfer confirmation window has expired.")

            # 6. Revalidate beneficiary
            beneficiary = self._repository.get_beneficiary_for_customer(
                transfer.beneficiary_id,
                customer_id,
            )
            if beneficiary is None or not beneficiary.is_active:
                raise ValidationError("Beneficiary is no longer active or valid.")

            # 7. Lock source account (and internal destination account in sorted UUID order)
            account_ids = [transfer.source_account_id]
            dest_account_id: uuid.UUID | None = None
            if transfer.beneficiary_snapshot_is_internal:
                if beneficiary.internal_account_id is None:
                    raise ValidationError("Internal beneficiary account reference is missing.")
                if beneficiary.internal_account_id == transfer.source_account_id:
                    raise ValidationError("Source and destination accounts must be different.")
                dest_account_id = beneficiary.internal_account_id
                account_ids.append(dest_account_id)

            locked_accounts = self._repository.lock_accounts_by_ids(account_ids)
            source_account = locked_accounts.get(transfer.source_account_id)
            if source_account is None or source_account.customer_id != customer_id:
                raise NotFoundError("Source account not found.")
            if source_account.status != AccountStatus.ACTIVE:
                raise ValidationError("Source account is not active.")
            if source_account.currency != transfer.currency:
                raise ValidationError("Transfer currency does not match source account currency.")

            dest_account = None
            if dest_account_id is not None:
                dest_account = locked_accounts.get(dest_account_id)
                if dest_account is None or dest_account.status != AccountStatus.ACTIVE:
                    raise ValidationError("Destination internal account is invalid or inactive.")
                if dest_account.currency != transfer.currency:
                    raise ValidationError(
                        "Transfer currency does not match destination account currency."
                    )

            # 8. Recheck available balance under row lock
            verify_sufficient_balance(source_account, transfer.amount)

            # 9. Transition PENDING_CLIENT_CONFIRMATION -> CONFIRMED
            transfer.status = TransferStatus.CONFIRMED
            transfer.confirmed_at = now
            self._audit.record(
                actor_user_id=actor_user_id,
                action="TRANSFER_CONFIRMED",
                entity_type="transfer",
                entity_id=str(transfer.id),
                details={
                    "confirmation_version": transfer.confirmation_version,
                    "amount": str(transfer.amount),
                    "currency": transfer.currency,
                },
            )

            # 10. Execute atomic simulated debit (and internal credit if applicable)
            source_account.balance = source_account.balance - transfer.amount
            description = (
                transfer.description
                or f"Transfer to {transfer.beneficiary_snapshot_name}"
            )
            debit_tx = Transaction(
                account_id=source_account.id,
                transfer_id=transfer.id,
                transaction_type=TransactionType.TRANSFER,
                direction=TransactionDirection.DEBIT,
                amount=transfer.amount,
                currency=transfer.currency,
                category="Transfer",
                description=description,
                transaction_date=now,
                status=TransactionStatus.COMPLETED,
            )
            self._repository.add_transaction(debit_tx)

            if dest_account is not None:
                dest_account.balance = dest_account.balance + transfer.amount
                credit_tx = Transaction(
                    account_id=dest_account.id,
                    transfer_id=transfer.id,
                    transaction_type=TransactionType.TRANSFER,
                    direction=TransactionDirection.CREDIT,
                    amount=transfer.amount,
                    currency=transfer.currency,
                    category="Transfer",
                    description=f"Transfer received from {mask_account_number(source_account.account_number)}",
                    transaction_date=now,
                    status=TransactionStatus.COMPLETED,
                )
                self._repository.add_transaction(credit_tx)

            # 11. Transition CONFIRMED -> EXECUTED
            validate_transfer_transition(transfer.status, TransferStatus.EXECUTED)
            transfer.status = TransferStatus.EXECUTED
            transfer.executed_at = now
            self._audit.record(
                actor_user_id=actor_user_id,
                action="TRANSFER_EXECUTED",
                entity_type="transfer",
                entity_id=str(transfer.id),
                details={
                    "amount": str(transfer.amount),
                    "currency": transfer.currency,
                    "is_internal": transfer.beneficiary_snapshot_is_internal,
                    "debit_source_masked": mask_account_number(source_account.account_number),
                },
            )

            self._db.commit()
        except ConflictError:
            # Expired transition already committed above; other conflicts rollback cleanly.
            if self._db.in_transaction():
                self._db.rollback()
            raise
        except (NotFoundError, ValidationError):
            self._db.rollback()
            raise
        except Exception as exc:
            self._db.rollback()
            self._record_failure_safely(
                actor_user_id=actor_user_id,
                transfer_id=transfer_id,
                reason=type(exc).__name__,
            )
            raise

        self._db.refresh(transfer)
        return TransferResponse.model_validate(transfer)

    def cancel_transfer(
        self,
        *,
        transfer_id: uuid.UUID,
        customer_id: uuid.UUID,
        actor_user_id: uuid.UUID,
    ) -> TransferResponse:
        """Cancel a transfer when its current state allows cancellation."""
        try:
            transfer = self._repository.get_by_id_for_customer_for_update(
                transfer_id,
                customer_id,
            )
            if transfer is None:
                raise NotFoundError("Transfer not found.")

            validate_transfer_transition(transfer.status, TransferStatus.CANCELLED)
            transfer.status = TransferStatus.CANCELLED
            self._audit.record(
                actor_user_id=actor_user_id,
                action="TRANSFER_CANCELLED",
                entity_type="transfer",
                entity_id=str(transfer.id),
                details={"status": TransferStatus.CANCELLED.value},
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        self._db.refresh(transfer)
        return TransferResponse.model_validate(transfer)

    def _record_failure_safely(
        self,
        *,
        actor_user_id: uuid.UUID,
        transfer_id: uuid.UUID,
        reason: str,
    ) -> None:
        """Best-effort audit record for unexpected execution failures."""
        try:
            self._audit.record(
                actor_user_id=actor_user_id,
                action="TRANSFER_FAILED",
                entity_type="transfer",
                entity_id=str(transfer_id),
                details={"error_type": reason},
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
