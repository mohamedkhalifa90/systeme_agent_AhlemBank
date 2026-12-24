"""SQLAlchemy 2.0 repository for the administrative approval queue.

The queue is backed by pending CardRequest and Dispute rows. Approval rows are
created only when an administrator records a decision; they remain immutable
history and are never treated as the pending-work resource.
"""

from __future__ import annotations

import uuid

from sqlalchemy import String, case, cast, func, literal, or_, select, union_all
from sqlalchemy.orm import Session

from app.banking.approvals.models import Approval
from app.banking.cards.models import Card, CardRequest, CardRequestStatus
from app.banking.disputes.models import Dispute, DisputeStatus
from app.banking.transactions.models import Transaction

CARD_REQUEST_KIND = "CARD_REQUEST"
DISPUTE_KIND = "DISPUTE"

_CARD_PENDING_STATUSES = (CardRequestStatus.PENDING_ADMIN_APPROVAL,)
_CARD_APPROVED_STATUSES = (
    CardRequestStatus.APPROVED,
    CardRequestStatus.EXECUTED,
)
_DISPUTE_APPROVED_STATUSES = (
    DisputeStatus.APPROVED,
    DisputeStatus.REGISTERED,
)


def _card_approval_status_expression():
    return case(
        (CardRequest.status.in_(_CARD_PENDING_STATUSES), "PENDING"),
        (CardRequest.status.in_(_CARD_APPROVED_STATUSES), "APPROVED"),
        (CardRequest.status == CardRequestStatus.REJECTED, "REJECTED"),
        else_="OTHER",
    )


def _dispute_approval_status_expression():
    return case(
        (Dispute.status == DisputeStatus.PENDING_ADMIN_APPROVAL, "PENDING"),
        (Dispute.status.in_(_DISPUTE_APPROVED_STATUSES), "APPROVED"),
        (Dispute.status == DisputeStatus.REJECTED, "REJECTED"),
        else_="OTHER",
    )


class ApprovalRepository:
    """Data access for approval queue targets and persisted Approval decisions."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_target_page(
        self,
        *,
        approval_status: str | None = None,
        request_type: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[tuple[str, CardRequest | Dispute]], int]:
        """Return one deterministic page of CardRequest/Dispute approval targets."""
        card_stmt = select(
            CardRequest.id.label("id"),
            literal(CARD_REQUEST_KIND).label("kind"),
            cast(CardRequest.request_type, String).label("request_type"),
            _card_approval_status_expression().label("approval_status"),
            CardRequest.created_at.label("created_at"),
        )
        dispute_stmt = select(
            Dispute.id.label("id"),
            literal(DISPUTE_KIND).label("kind"),
            literal("DISPUTE").label("request_type"),
            _dispute_approval_status_expression().label("approval_status"),
            Dispute.created_at.label("created_at"),
        )
        targets = union_all(card_stmt, dispute_stmt).subquery()

        stmt = select(targets.c.id, targets.c.kind, targets.c.created_at)
        if approval_status is not None:
            stmt = stmt.where(targets.c.approval_status == approval_status)
        if request_type is not None:
            stmt = stmt.where(targets.c.request_type == request_type)

        count_stmt = select(func.count()).select_from(stmt.subquery())
        total = int(self._db.scalar(count_stmt) or 0)

        page_stmt = (
            stmt.order_by(targets.c.created_at.desc(), targets.c.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        rows = self._db.execute(page_stmt).all()

        card_ids = [row._mapping["id"] for row in rows if row._mapping["kind"] == CARD_REQUEST_KIND]
        dispute_ids = [row._mapping["id"] for row in rows if row._mapping["kind"] == DISPUTE_KIND]

        card_entities = {
            entity.id: entity
            for entity in self._db.scalars(
                select(CardRequest).where(CardRequest.id.in_(card_ids))
            ).all()
        } if card_ids else {}
        dispute_entities = {
            entity.id: entity
            for entity in self._db.scalars(
                select(Dispute).where(Dispute.id.in_(dispute_ids))
            ).all()
        } if dispute_ids else {}

        items: list[tuple[str, CardRequest | Dispute]] = []
        for row in rows:
            mapping = row._mapping
            if mapping["kind"] == CARD_REQUEST_KIND:
                entity = card_entities.get(mapping["id"])
            else:
                entity = dispute_entities.get(mapping["id"])
            if entity is not None:
                items.append((mapping["kind"], entity))
        return items, total

    def get_target_kinds(self, approval_id: uuid.UUID) -> list[str]:
        """Return whether the approval identifier matches card request and/or dispute rows."""
        stmt = union_all(
            select(literal(CARD_REQUEST_KIND).label("kind")).where(
                CardRequest.id == approval_id
            ),
            select(literal(DISPUTE_KIND).label("kind")).where(
                Dispute.id == approval_id
            ),
        )
        return list(self._db.scalars(stmt).all())

    def get_card_request_by_id(self, card_request_id: uuid.UUID) -> CardRequest | None:
        """Return a CardRequest by ID."""
        return self._db.scalar(select(CardRequest).where(CardRequest.id == card_request_id))

    def get_card_request_for_update(self, card_request_id: uuid.UUID) -> CardRequest | None:
        """Lock and return a CardRequest row for an approval decision."""
        return self._db.scalar(
            select(CardRequest)
            .where(CardRequest.id == card_request_id)
            .with_for_update()
        )

    def get_dispute_by_id(self, dispute_id: uuid.UUID) -> Dispute | None:
        """Return a Dispute by ID."""
        return self._db.scalar(select(Dispute).where(Dispute.id == dispute_id))

    def get_dispute_for_update(self, dispute_id: uuid.UUID) -> Dispute | None:
        """Lock and return a Dispute row for an approval decision."""
        return self._db.scalar(
            select(Dispute).where(Dispute.id == dispute_id).with_for_update()
        )

    def get_card_by_id(self, card_id: uuid.UUID) -> Card | None:
        """Return a Card by ID."""
        return self._db.scalar(select(Card).where(Card.id == card_id))

    def get_card_for_update(self, card_id: uuid.UUID) -> Card | None:
        """Lock and return a Card row for a card-request decision."""
        return self._db.scalar(select(Card).where(Card.id == card_id).with_for_update())

    def get_transaction_by_id(self, transaction_id: uuid.UUID) -> Transaction | None:
        """Return a Transaction by ID for dispute review context."""
        return self._db.scalar(
            select(Transaction).where(Transaction.id == transaction_id)
        )

    def get_approvals_for_target(self, kind: str, target_id: uuid.UUID) -> list[Approval]:
        """Return all Approval decision records for one target, newest first."""
        if kind == CARD_REQUEST_KIND:
            stmt = select(Approval).where(Approval.card_request_id == target_id)
        else:
            stmt = select(Approval).where(Approval.dispute_id == target_id)
        stmt = stmt.order_by(
            Approval.decided_at.desc(),
            Approval.created_at.desc(),
            Approval.id.desc(),
        )
        return list(self._db.scalars(stmt).all())

    def get_latest_approvals(
        self,
        *,
        card_request_ids: list[uuid.UUID],
        dispute_ids: list[uuid.UUID],
    ) -> list[Approval]:
        """Return Approval decisions for a page of targets, newest first."""
        conditions = []
        if card_request_ids:
            conditions.append(Approval.card_request_id.in_(card_request_ids))
        if dispute_ids:
            conditions.append(Approval.dispute_id.in_(dispute_ids))
        if not conditions:
            return []
        stmt = (
            select(Approval)
            .where(or_(*conditions))
            .order_by(
                Approval.decided_at.desc(),
                Approval.created_at.desc(),
                Approval.id.desc(),
            )
        )
        return list(self._db.scalars(stmt).all())

    def add(self, approval: Approval) -> Approval:
        """Stage a new Approval decision record in the current session."""
        self._db.add(approval)
        return approval
