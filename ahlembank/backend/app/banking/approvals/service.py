"""Business service layer for administrative approval decisions.

Framework-agnostic: enforces BANKING_ADMIN-reviewed transitions, row locking,
atomic SQLAlchemy transactions, and append-only AuditLog recording. Approval
rows are immutable decision records; pending work remains on CardRequest and
Dispute rows so the existing schema is preserved.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.banking.approvals.models import Approval, ApprovalDecision
from app.banking.approvals.repository import (
    CARD_REQUEST_KIND,
    DISPUTE_KIND,
    ApprovalRepository,
)
from app.banking.approvals.schemas import (
    ApprovalDecisionResponse,
    ApprovalDetailResponse,
    ApprovalFilterParams,
    ApprovalListResponse,
    ApprovalQueueItemResponse,
    ApprovalQueueStatus,
    ApprovalRequestType,
    CardRequestApprovalDetail,
    DisputeApprovalDetail,
    TransactionApprovalDetail,
)
from app.banking.audit.repository import AuditRepository
from app.banking.cards.models import (
    Card,
    CardRequest,
    CardRequestStatus,
    CardRequestType,
    CardStatus,
)
from app.banking.disputes.models import Dispute, DisputeStatus
from app.banking.transactions.models import Transaction
from app.core.exceptions import ConflictError, NotFoundError, ValidationError


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class _LockedTarget:
    kind: str
    card_request: CardRequest | None = None
    card: Card | None = None
    dispute: Dispute | None = None


class ApprovalService:
    """Administrative queue listing, inspection, approval, and rejection."""

    def __init__(
        self,
        db: Session,
        repository: ApprovalRepository,
        audit_repository: AuditRepository,
    ) -> None:
        self._db = db
        self._repository = repository
        self._audit = audit_repository

    def list_approvals(
        self,
        filters: ApprovalFilterParams,
    ) -> ApprovalListResponse:
        """Return a paginated, deterministically sorted approval queue."""
        targets, total = self._repository.list_target_page(
            approval_status=filters.status.value if filters.status else None,
            request_type=filters.request_type.value if filters.request_type else None,
            page=filters.page,
            page_size=filters.page_size,
        )

        card_request_ids = [
            entity.id for kind, entity in targets if kind == CARD_REQUEST_KIND
        ]
        dispute_ids = [entity.id for kind, entity in targets if kind == DISPUTE_KIND]
        approvals = self._repository.get_latest_approvals(
            card_request_ids=card_request_ids,
            dispute_ids=dispute_ids,
        )
        latest_by_target = self._latest_approval_by_target(approvals)

        items = [
            self._build_queue_item(kind, entity, latest_by_target)
            for kind, entity in targets
        ]
        total_pages = math.ceil(total / filters.page_size) if total > 0 else 0
        return ApprovalListResponse(
            items=items,
            total=total,
            page=filters.page,
            page_size=filters.page_size,
            total_pages=total_pages,
        )

    def get_target(self, target_id: uuid.UUID) -> ApprovalDetailResponse:
        """Return administrative detail for one approval target."""
        kind = self._resolve_target_kind(target_id)
        entity = self._get_target_entity(kind, target_id)
        approvals = self._repository.get_approvals_for_target(kind, target_id)
        return self._build_detail(kind, entity, approvals)

    def approve(
        self,
        *,
        target_id: uuid.UUID,
        reviewer_user_id: uuid.UUID,
        comment: str | None = None,
    ) -> ApprovalDecisionResponse:
        """Approve a pending card request or dispute and apply its simulated effect.

        Approval executes the request directly: CardRequest transitions to
        EXECUTED and Dispute to REGISTERED. The intermediate APPROVED enum
        values are intentionally skipped because each model documents approval
        as the gate *before* execution/registration. No refund, balance, or
        transaction mutation is performed for disputes.
        """
        normalized_comment = (comment or "").strip() or None
        try:
            target = self._lock_pending_target(target_id)
            now = _utc_now()

            if target.kind == CARD_REQUEST_KIND:
                card_request = target.card_request
                card = target.card
                if card_request is None or card is None:
                    raise NotFoundError("Card request not found.")
                if card_request.request_type == CardRequestType.BLOCK:
                    if card.status != CardStatus.ACTIVE:
                        raise ConflictError("Card is already blocked.")
                    card.status = CardStatus.BLOCKED
                    card_action = "CARD_BLOCKED"
                elif card_request.request_type == CardRequestType.UNBLOCK:
                    if card.status != CardStatus.BLOCKED:
                        raise ConflictError("Card is already active.")
                    card.status = CardStatus.ACTIVE
                    card_action = "CARD_UNBLOCKED"
                else:
                    raise ValidationError("Unsupported card request type.")

                card_request.status = CardRequestStatus.EXECUTED
                card_request.processed_at = now
                approval = self._record_approval(
                    reviewer_user_id=reviewer_user_id,
                    decision=ApprovalDecision.APPROVED,
                    comment=normalized_comment,
                    decided_at=now,
                    card_request_id=card_request.id,
                )
                self._audit.record(
                    actor_user_id=reviewer_user_id,
                    action="APPROVAL_APPROVED",
                    entity_type="approval",
                    entity_id=str(approval.id),
                    details={
                        "card_request_id": str(card_request.id),
                        "request_type": card_request.request_type.value,
                        "decision": ApprovalDecision.APPROVED.value,
                        "approval_version": approval.approval_version,
                    },
                )
                self._audit.record(
                    actor_user_id=reviewer_user_id,
                    action=card_action,
                    entity_type="card",
                    entity_id=str(card.id),
                    details={
                        "card_request_id": str(card_request.id),
                        "request_type": card_request.request_type.value,
                        "status": card.status.value,
                    },
                )
            else:
                dispute = target.dispute
                if dispute is None:
                    raise NotFoundError("Dispute not found.")
                dispute.status = DisputeStatus.REGISTERED
                approval = self._record_approval(
                    reviewer_user_id=reviewer_user_id,
                    decision=ApprovalDecision.APPROVED,
                    comment=normalized_comment,
                    decided_at=now,
                    dispute_id=dispute.id,
                )
                self._audit.record(
                    actor_user_id=reviewer_user_id,
                    action="APPROVAL_APPROVED",
                    entity_type="approval",
                    entity_id=str(approval.id),
                    details={
                        "dispute_id": str(dispute.id),
                        "request_type": ApprovalRequestType.DISPUTE.value,
                        "decision": ApprovalDecision.APPROVED.value,
                        "approval_version": approval.approval_version,
                    },
                )
                self._audit.record(
                    actor_user_id=reviewer_user_id,
                    action="DISPUTE_APPROVED",
                    entity_type="dispute",
                    entity_id=str(dispute.id),
                    details={
                        "transaction_id": str(dispute.transaction_id),
                        "status": dispute.status.value,
                    },
                )

            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        self._db.refresh(approval)
        return ApprovalDecisionResponse.model_validate(approval)

    def reject(
        self,
        *,
        target_id: uuid.UUID,
        reviewer_user_id: uuid.UUID,
        comment: str,
    ) -> ApprovalDecisionResponse:
        """Reject a pending card request or dispute without changing card/account state."""
        normalized_comment = (comment or "").strip()
        if not normalized_comment:
            raise ValidationError("Rejection comment is required.")

        try:
            target = self._lock_pending_target(target_id)
            now = _utc_now()

            if target.kind == CARD_REQUEST_KIND:
                card_request = target.card_request
                if card_request is None:
                    raise NotFoundError("Card request not found.")
                card_request.status = CardRequestStatus.REJECTED
                card_request.processed_at = now
                approval = self._record_approval(
                    reviewer_user_id=reviewer_user_id,
                    decision=ApprovalDecision.REJECTED,
                    comment=normalized_comment,
                    decided_at=now,
                    card_request_id=card_request.id,
                )
                self._audit.record(
                    actor_user_id=reviewer_user_id,
                    action="APPROVAL_REJECTED",
                    entity_type="approval",
                    entity_id=str(approval.id),
                    details={
                        "card_request_id": str(card_request.id),
                        "request_type": card_request.request_type.value,
                        "decision": ApprovalDecision.REJECTED.value,
                        "approval_version": approval.approval_version,
                    },
                )
                self._audit.record(
                    actor_user_id=reviewer_user_id,
                    action="CARD_REQUEST_REJECTED",
                    entity_type="card_request",
                    entity_id=str(card_request.id),
                    details={
                        "request_type": card_request.request_type.value,
                        "status": card_request.status.value,
                    },
                )
            else:
                dispute = target.dispute
                if dispute is None:
                    raise NotFoundError("Dispute not found.")
                dispute.status = DisputeStatus.REJECTED
                dispute.resolved_at = now
                approval = self._record_approval(
                    reviewer_user_id=reviewer_user_id,
                    decision=ApprovalDecision.REJECTED,
                    comment=normalized_comment,
                    decided_at=now,
                    dispute_id=dispute.id,
                )
                self._audit.record(
                    actor_user_id=reviewer_user_id,
                    action="APPROVAL_REJECTED",
                    entity_type="approval",
                    entity_id=str(approval.id),
                    details={
                        "dispute_id": str(dispute.id),
                        "request_type": ApprovalRequestType.DISPUTE.value,
                        "decision": ApprovalDecision.REJECTED.value,
                        "approval_version": approval.approval_version,
                    },
                )
                self._audit.record(
                    actor_user_id=reviewer_user_id,
                    action="DISPUTE_REJECTED",
                    entity_type="dispute",
                    entity_id=str(dispute.id),
                    details={
                        "transaction_id": str(dispute.transaction_id),
                        "status": dispute.status.value,
                    },
                )

            self._db.commit()
        except Exception:
            self._db.rollback()
            raise

        self._db.refresh(approval)
        return ApprovalDecisionResponse.model_validate(approval)

    def _lock_pending_target(self, target_id: uuid.UUID) -> _LockedTarget:
        """Resolve and lock the pending approval target, revalidating its state."""
        kind = self._resolve_target_kind(target_id)
        if kind == CARD_REQUEST_KIND:
            card_request = self._repository.get_card_request_for_update(target_id)
            if card_request is None:
                raise NotFoundError("Card request not found.")
            if card_request.status != CardRequestStatus.PENDING_ADMIN_APPROVAL:
                raise ConflictError("Approval request is not pending.")
            card = self._repository.get_card_for_update(card_request.card_id)
            if card is None:
                raise NotFoundError("Card not found.")
            return _LockedTarget(kind=kind, card_request=card_request, card=card)

        dispute = self._repository.get_dispute_for_update(target_id)
        if dispute is None:
            raise NotFoundError("Dispute not found.")
        if dispute.status != DisputeStatus.PENDING_ADMIN_APPROVAL:
            raise ConflictError("Approval request is not pending.")
        return _LockedTarget(kind=kind, dispute=dispute)

    def _resolve_target_kind(self, target_id: uuid.UUID) -> str:
        kinds = self._repository.get_target_kinds(target_id)
        if not kinds:
            raise NotFoundError("Approval request not found.")
        if len(kinds) > 1:
            raise ConflictError("Approval identifier is ambiguous.")
        return kinds[0]

    def _get_target_entity(self, kind: str, target_id: uuid.UUID):
        if kind == CARD_REQUEST_KIND:
            entity = self._repository.get_card_request_by_id(target_id)
            if entity is None:
                raise NotFoundError("Card request not found.")
            return entity
        entity = self._repository.get_dispute_by_id(target_id)
        if entity is None:
            raise NotFoundError("Dispute not found.")
        return entity

    def _record_approval(
        self,
        *,
        reviewer_user_id: uuid.UUID,
        decision: ApprovalDecision,
        comment: str | None,
        decided_at: datetime,
        card_request_id: uuid.UUID | None = None,
        dispute_id: uuid.UUID | None = None,
    ) -> Approval:
        """Persist one immutable Approval decision record.

        ``approval_version`` is fixed at 1: repeat decisions are prevented
        upstream by the pending-status revalidation under row lock (409), so
        versioning is not exercised by the current single-decision lifecycle.
        """
        approval = Approval(
            reviewer_id=reviewer_user_id,
            card_request_id=card_request_id,
            dispute_id=dispute_id,
            decision=decision,
            comment=comment,
            approval_version=1,
            decided_at=decided_at,
        )
        self._repository.add(approval)
        self._db.flush()
        return approval

    @staticmethod
    def _latest_approval_by_target(approvals: list[Approval]) -> dict[uuid.UUID, Approval]:
        """Map each target ID to its newest Approval decision."""
        latest: dict[uuid.UUID, Approval] = {}
        for approval in approvals:
            target_id = approval.card_request_id or approval.dispute_id
            if target_id is not None and target_id not in latest:
                latest[target_id] = approval
        return latest

    @staticmethod
    def _queue_status(kind: str, status) -> ApprovalQueueStatus:
        if kind == CARD_REQUEST_KIND:
            if status == CardRequestStatus.PENDING_ADMIN_APPROVAL:
                return ApprovalQueueStatus.PENDING
            if status in (CardRequestStatus.APPROVED, CardRequestStatus.EXECUTED):
                return ApprovalQueueStatus.APPROVED
            if status == CardRequestStatus.REJECTED:
                return ApprovalQueueStatus.REJECTED
            return ApprovalQueueStatus.OTHER

        if status == DisputeStatus.PENDING_ADMIN_APPROVAL:
            return ApprovalQueueStatus.PENDING
        if status in (DisputeStatus.APPROVED, DisputeStatus.REGISTERED):
            return ApprovalQueueStatus.APPROVED
        if status == DisputeStatus.REJECTED:
            return ApprovalQueueStatus.REJECTED
        return ApprovalQueueStatus.OTHER

    @staticmethod
    def _request_type(kind: str, entity) -> ApprovalRequestType:
        if kind == CARD_REQUEST_KIND:
            return ApprovalRequestType(entity.request_type.value)
        return ApprovalRequestType.DISPUTE

    def _build_queue_item(
        self,
        kind: str,
        entity,
        latest_by_target: dict[uuid.UUID, Approval],
    ) -> ApprovalQueueItemResponse:
        latest = latest_by_target.get(entity.id)
        return ApprovalQueueItemResponse(
            id=entity.id,
            request_type=self._request_type(kind, entity),
            status=self._queue_status(kind, entity.status),
            target_status=entity.status.value,
            customer_id=entity.customer_id,
            card_id=entity.card_id if kind == CARD_REQUEST_KIND else None,
            transaction_id=entity.transaction_id if kind == DISPUTE_KIND else None,
            decision=latest.decision if latest else None,
            reviewer_id=latest.reviewer_id if latest else None,
            decided_at=latest.decided_at if latest else None,
            approval_version=latest.approval_version if latest else None,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
        )

    def _build_detail(
        self,
        kind: str,
        entity,
        approvals: list[Approval],
    ) -> ApprovalDetailResponse:
        card_request_detail = None
        dispute_detail = None

        if kind == CARD_REQUEST_KIND:
            card = self._repository.get_card_by_id(entity.card_id)
            if card is None:
                raise NotFoundError("Card not found.")
            card_request_detail = CardRequestApprovalDetail(
                id=entity.id,
                card_id=entity.card_id,
                request_type=entity.request_type,
                reason=entity.reason,
                status=entity.status,
                processed_at=entity.processed_at,
                card_status=card.status,
                masked_number=card.masked_number,
                created_at=entity.created_at,
                updated_at=entity.updated_at,
            )
        else:
            transaction = self._repository.get_transaction_by_id(entity.transaction_id)
            transaction_detail = None
            if transaction is not None:
                transaction_detail = TransactionApprovalDetail(
                    id=transaction.id,
                    account_id=transaction.account_id,
                    transaction_type=transaction.transaction_type,
                    direction=transaction.direction,
                    amount=transaction.amount,
                    currency=transaction.currency,
                    status=transaction.status,
                    transaction_date=transaction.transaction_date,
                    description=transaction.description,
                )
            dispute_detail = DisputeApprovalDetail(
                id=entity.id,
                transaction_id=entity.transaction_id,
                reason=entity.reason,
                description=entity.description,
                status=entity.status,
                resolved_at=entity.resolved_at,
                transaction=transaction_detail,
                created_at=entity.created_at,
                updated_at=entity.updated_at,
            )

        return ApprovalDetailResponse(
            id=entity.id,
            request_type=self._request_type(kind, entity),
            status=self._queue_status(kind, entity.status),
            target_status=entity.status.value,
            customer_id=entity.customer_id,
            card_request=card_request_detail,
            dispute=dispute_detail,
            decisions=[ApprovalDecisionResponse.model_validate(a) for a in approvals],
            created_at=entity.created_at,
            updated_at=entity.updated_at,
        )
