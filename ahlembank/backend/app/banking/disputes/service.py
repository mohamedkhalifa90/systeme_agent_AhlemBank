"""Business service layer for customer transaction Disputes.

Framework-agnostic: never resolves, refunds, or registers disputes automatically
(administrative approval is reserved for Phase 4.5).
"""

from __future__ import annotations

import math
import uuid

from sqlalchemy.orm import Session

from app.banking.audit.repository import AuditRepository
from app.banking.disputes.models import Dispute, DisputeStatus
from app.banking.disputes.repository import DisputeRepository
from app.banking.disputes.schemas import (
    DisputeCreateRequest,
    DisputeFilterParams,
    DisputeListResponse,
    DisputeResponse,
)
from app.banking.transactions.models import TransactionStatus
from app.core.exceptions import ConflictError, NotFoundError, ValidationError


class DisputeService:
    """Customer transaction dispute consultation and submission."""

    def __init__(
        self,
        db: Session,
        repository: DisputeRepository,
        audit_repository: AuditRepository,
    ) -> None:
        self._db = db
        self._repository = repository
        self._audit = audit_repository

    def list_disputes(
        self,
        customer_id: uuid.UUID,
        filters: DisputeFilterParams,
    ) -> DisputeListResponse:
        """Return paginated disputes belonging to the authenticated customer."""
        disputes, total = self._repository.list_for_customer(
            customer_id=customer_id,
            transaction_id=filters.transaction_id,
            status=filters.status,
            page=filters.page,
            page_size=filters.page_size,
        )
        total_pages = math.ceil(total / filters.page_size) if total > 0 else 0
        items = [DisputeResponse.model_validate(d) for d in disputes]
        return DisputeListResponse(
            items=items,
            total=total,
            page=filters.page,
            page_size=filters.page_size,
            total_pages=total_pages,
        )

    def get_dispute(
        self,
        dispute_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> DisputeResponse:
        """Return a dispute if owned by the customer, else raise NotFoundError."""
        dispute = self._repository.get_by_id_for_customer(dispute_id, customer_id)
        if dispute is None:
            raise NotFoundError("Dispute not found.")
        return DisputeResponse.model_validate(dispute)

    def create_dispute(
        self,
        *,
        customer_id: uuid.UUID,
        actor_user_id: uuid.UUID,
        payload: DisputeCreateRequest,
    ) -> DisputeResponse:
        """Validate transaction eligibility and submit a dispute for admin approval."""
        try:
            transaction = self._repository.get_transaction_for_customer_for_update(
                payload.transaction_id,
                customer_id,
            )
            if transaction is None:
                raise NotFoundError("Transaction not found.")

            if transaction.status != TransactionStatus.COMPLETED:
                raise ValidationError(
                    "Only completed transactions are eligible for dispute."
                )

            if self._repository.has_active_dispute_for_transaction(transaction.id):
                raise ConflictError(
                    "An active dispute already exists for this transaction."
                )

            dispute = Dispute(
                customer_id=customer_id,
                transaction_id=transaction.id,
                reason=payload.reason,
                description=payload.description,
                status=DisputeStatus.PENDING_ADMIN_APPROVAL,
            )
            self._repository.add(dispute)
            self._db.flush()

            self._audit.record(
                actor_user_id=actor_user_id,
                action="DISPUTE_CREATED",
                entity_type="dispute",
                entity_id=str(dispute.id),
                details={
                    "transaction_id": str(transaction.id),
                    "status": dispute.status.value,
                },
            )
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        self._db.refresh(dispute)
        return DisputeResponse.model_validate(dispute)
