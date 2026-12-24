"""Phase 4.5 unit tests — administrative approvals, RBAC, transitions, and audit."""

from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.dependencies import CurrentUserContext, get_current_user, get_db
from app.banking.approvals.models import Approval, ApprovalDecision
from app.banking.approvals.repository import CARD_REQUEST_KIND, DISPUTE_KIND
from app.banking.cards.models import (
    CardRequestStatus,
    CardRequestType,
    CardStatus,
    CardType,
)
from app.banking.disputes.models import DisputeStatus
from app.banking.transactions.models import (
    TransactionDirection,
    TransactionStatus,
    TransactionType,
)
from app.identity.models import RoleName
from app.main import create_app


class _FakeDB:
    def __init__(self):
        self.committed = 0
        self.rolled_back = 0

    def flush(self):
        pass

    def commit(self):
        self.committed += 1

    def rollback(self):
        self.rolled_back += 1

    def refresh(self, _obj):
        pass


class _FakeAuditRepo:
    def __init__(self):
        self.events = []

    def record(self, *, actor_user_id, action, entity_type, entity_id, details=None):
        self.events.append(
            {
                "actor_user_id": actor_user_id,
                "action": action,
                "entity_type": entity_type,
                "entity_id": entity_id,
                "details": details,
            }
        )


def _queue_status(kind: str, status):
    if kind == CARD_REQUEST_KIND:
        if status == CardRequestStatus.PENDING_ADMIN_APPROVAL:
            return "PENDING"
        if status in (CardRequestStatus.APPROVED, CardRequestStatus.EXECUTED):
            return "APPROVED"
        if status == CardRequestStatus.REJECTED:
            return "REJECTED"
        return "OTHER"
    if status == DisputeStatus.PENDING_ADMIN_APPROVAL:
        return "PENDING"
    if status in (DisputeStatus.APPROVED, DisputeStatus.REGISTERED):
        return "APPROVED"
    if status == DisputeStatus.REJECTED:
        return "REJECTED"
    return "OTHER"


class _InMemoryStore:
    def __init__(self):
        self.now = datetime(2026, 12, 24, 17, 0, 0, tzinfo=timezone.utc)
        self.admin_id = uuid.uuid4()
        self.client_id = uuid.uuid4()
        self.system_admin_id = uuid.uuid4()
        self.customer_id = uuid.uuid4()
        self.account_id = uuid.uuid4()

        self.card_active = SimpleNamespace(
            id=uuid.uuid4(),
            account_id=self.account_id,
            masked_number="**** **** **** 1234",
            card_type=CardType.DEBIT,
            status=CardStatus.ACTIVE,
            created_at=self.now,
            updated_at=self.now,
        )
        self.card_blocked = SimpleNamespace(
            id=uuid.uuid4(),
            account_id=self.account_id,
            masked_number="**** **** **** 5678",
            card_type=CardType.PREPAID,
            status=CardStatus.BLOCKED,
            created_at=self.now,
            updated_at=self.now,
        )
        self.card_already_blocked = SimpleNamespace(
            id=uuid.uuid4(),
            account_id=self.account_id,
            masked_number="**** **** **** 9999",
            card_type=CardType.CREDIT,
            status=CardStatus.BLOCKED,
            created_at=self.now,
            updated_at=self.now,
        )
        self.cards = {
            c.id: c
            for c in (self.card_active, self.card_blocked, self.card_already_blocked)
        }

        self.transaction = SimpleNamespace(
            id=uuid.uuid4(),
            account_id=self.account_id,
            transaction_type=TransactionType.CARD_PAYMENT,
            direction=TransactionDirection.DEBIT,
            amount=Decimal("75.00"),
            currency="TND",
            status=TransactionStatus.COMPLETED,
            transaction_date=self.now,
            description="Merchant charge",
        )
        self.account_balance = Decimal("1000.00")

        self.card_requests = [
            SimpleNamespace(
                id=uuid.uuid4(),
                card_id=self.card_active.id,
                customer_id=self.customer_id,
                request_type=CardRequestType.BLOCK,
                reason="Card misplaced",
                status=CardRequestStatus.PENDING_ADMIN_APPROVAL,
                processed_at=None,
                created_at=self.now,
                updated_at=self.now,
            ),
            SimpleNamespace(
                id=uuid.uuid4(),
                card_id=self.card_blocked.id,
                customer_id=self.customer_id,
                request_type=CardRequestType.UNBLOCK,
                reason="Card found",
                status=CardRequestStatus.PENDING_ADMIN_APPROVAL,
                processed_at=None,
                created_at=self.now,
                updated_at=self.now,
            ),
            SimpleNamespace(
                id=uuid.uuid4(),
                card_id=self.card_already_blocked.id,
                customer_id=self.customer_id,
                request_type=CardRequestType.BLOCK,
                reason="Duplicate block attempt",
                status=CardRequestStatus.PENDING_ADMIN_APPROVAL,
                processed_at=None,
                created_at=self.now,
                updated_at=self.now,
            ),
        ]
        self.disputes = [
            SimpleNamespace(
                id=uuid.uuid4(),
                customer_id=self.customer_id,
                transaction_id=self.transaction.id,
                reason="Unrecognized charge",
                description="Customer does not recognize this transaction.",
                status=DisputeStatus.PENDING_ADMIN_APPROVAL,
                resolved_at=None,
                created_at=self.now,
                updated_at=self.now,
            ),
            SimpleNamespace(
                id=uuid.uuid4(),
                customer_id=self.customer_id,
                transaction_id=self.transaction.id,
                reason="Wrong amount",
                description="Amount appears incorrect.",
                status=DisputeStatus.PENDING_ADMIN_APPROVAL,
                resolved_at=None,
                created_at=self.now,
                updated_at=self.now,
            ),
        ]
        self.approvals: list[Approval] = []
        self.db = _FakeDB()
        self.audit = _FakeAuditRepo()

    def approval_repo(self):
        store = self

        class _Repo:
            def list_target_page(
                self, *, approval_status=None, request_type=None, page=1, page_size=20
            ):
                rows = []
                for req in store.card_requests:
                    rows.append((CARD_REQUEST_KIND, req))
                for dispute in store.disputes:
                    rows.append((DISPUTE_KIND, dispute))

                filtered = []
                for kind, entity in rows:
                    entity_request_type = (
                        entity.request_type.value if kind == CARD_REQUEST_KIND else "DISPUTE"
                    )
                    entity_status = _queue_status(kind, entity.status)
                    if approval_status is not None and entity_status != approval_status:
                        continue
                    if request_type is not None and entity_request_type != request_type:
                        continue
                    filtered.append((kind, entity))
                filtered.sort(
                    key=lambda item: (item[1].created_at, item[1].id), reverse=True
                )
                start = (page - 1) * page_size
                return filtered[start : start + page_size], len(filtered)

            def get_target_kinds(self, approval_id):
                kinds = []
                if any(r.id == approval_id for r in store.card_requests):
                    kinds.append(CARD_REQUEST_KIND)
                if any(d.id == approval_id for d in store.disputes):
                    kinds.append(DISPUTE_KIND)
                return kinds

            def get_card_request_by_id(self, card_request_id):
                return next(
                    (r for r in store.card_requests if r.id == card_request_id), None
                )

            def get_card_request_for_update(self, card_request_id):
                return self.get_card_request_by_id(card_request_id)

            def get_dispute_by_id(self, dispute_id):
                return next((d for d in store.disputes if d.id == dispute_id), None)

            def get_dispute_for_update(self, dispute_id):
                return self.get_dispute_by_id(dispute_id)

            def get_card_by_id(self, card_id):
                return store.cards.get(card_id)

            def get_card_for_update(self, card_id):
                return self.get_card_by_id(card_id)

            def get_transaction_by_id(self, transaction_id):
                return store.transaction if store.transaction.id == transaction_id else None

            def get_approvals_for_target(self, kind, target_id):
                rows = [
                    a
                    for a in store.approvals
                    if (kind == CARD_REQUEST_KIND and a.card_request_id == target_id)
                    or (kind == DISPUTE_KIND and a.dispute_id == target_id)
                ]
                rows.sort(
                    key=lambda a: (a.decided_at, a.created_at, a.id), reverse=True
                )
                return rows

            def get_latest_approvals(self, *, card_request_ids, dispute_ids):
                card_ids = set(card_request_ids)
                dispute_id_set = set(dispute_ids)
                rows = [
                    a
                    for a in store.approvals
                    if a.card_request_id in card_ids or a.dispute_id in dispute_id_set
                ]
                rows.sort(
                    key=lambda a: (a.decided_at, a.created_at, a.id), reverse=True
                )
                return rows

            def add(self, approval):
                if approval.id is None:
                    approval.id = uuid.uuid4()
                if approval.created_at is None:
                    approval.created_at = store.now
                store.approvals.append(approval)
                return approval

        return _Repo()


def _make_client(monkeypatch, store: _InMemoryStore, current_user: CurrentUserContext | None):
    from app.banking.approvals import router as approvals_router

    monkeypatch.setattr(
        approvals_router, "ApprovalRepository", lambda _db: store.approval_repo()
    )
    monkeypatch.setattr(approvals_router, "AuditRepository", lambda _db: store.audit)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: store.db
    if current_user is not None:
        app.dependency_overrides[get_current_user] = lambda: current_user
    return TestClient(app)


def _admin(store: _InMemoryStore) -> CurrentUserContext:
    return CurrentUserContext(
        user_id=store.admin_id,
        role=RoleName.BANKING_ADMIN.value,
        pdi=None,
        customer_id=None,
    )


def _client_user(store: _InMemoryStore) -> CurrentUserContext:
    return CurrentUserContext(
        user_id=store.client_id,
        role=RoleName.BANKING_CLIENT.value,
        pdi="PDI-CLIENT",
        customer_id=store.customer_id,
    )


def _system_admin(store: _InMemoryStore) -> CurrentUserContext:
    return CurrentUserContext(
        user_id=store.system_admin_id,
        role=RoleName.SYSTEM_ADMIN.value,
        pdi=None,
        customer_id=None,
    )


def test_approvals_fail_closed_and_role_enforcement(monkeypatch) -> None:
    store = _InMemoryStore()
    request_id = store.card_requests[0].id

    unauthenticated = _make_client(monkeypatch, store, current_user=None)
    assert unauthenticated.get("/api/v1/approvals").status_code == 401
    assert unauthenticated.get(f"/api/v1/approvals/{request_id}").status_code == 401
    assert unauthenticated.post(f"/api/v1/approvals/{request_id}/approve").status_code == 401
    assert (
        unauthenticated.post(
            f"/api/v1/approvals/{request_id}/reject", json={"comment": "No"}
        ).status_code
        == 401
    )

    client = _make_client(monkeypatch, store, current_user=_client_user(store))
    assert client.get("/api/v1/approvals").status_code == 403
    assert client.post(f"/api/v1/approvals/{request_id}/approve").status_code == 403

    system_admin = _make_client(monkeypatch, store, current_user=_system_admin(store))
    assert system_admin.get("/api/v1/approvals").status_code == 403
    assert system_admin.post(f"/api/v1/approvals/{request_id}/approve").status_code == 403

    admin = _make_client(monkeypatch, store, current_user=_admin(store))
    assert admin.get("/api/v1/approvals").status_code == 200


def test_approval_queue_listing_filters_detail_and_pagination(monkeypatch) -> None:
    store = _InMemoryStore()
    client = _make_client(monkeypatch, store, current_user=_admin(store))

    listed = client.get("/api/v1/approvals")
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 5
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert body["total_pages"] == 1
    assert {item["request_type"] for item in body["items"]} == {
        "BLOCK",
        "UNBLOCK",
        "DISPUTE",
    }
    assert all(item["status"] == "PENDING" for item in body["items"])

    assert client.get("/api/v1/approvals?status=PENDING").json()["total"] == 5
    assert client.get("/api/v1/approvals?request_type=BLOCK").json()["total"] == 2
    assert client.get("/api/v1/approvals?request_type=UNBLOCK").json()["total"] == 1
    assert client.get("/api/v1/approvals?request_type=DISPUTE").json()["total"] == 2
    paged = client.get("/api/v1/approvals?page=2&page_size=2")
    assert paged.status_code == 200
    assert paged.json()["total"] == 5
    assert paged.json()["total_pages"] == 3
    assert len(paged.json()["items"]) == 2

    block_request = store.card_requests[0]
    detail = client.get(f"/api/v1/approvals/{block_request.id}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["request_type"] == "BLOCK"
    assert detail_body["card_request"]["card_id"] == str(block_request.card_id)
    assert detail_body["card_request"]["card_status"] == "ACTIVE"
    assert detail_body["decisions"] == []

    dispute = store.disputes[0]
    dispute_detail = client.get(f"/api/v1/approvals/{dispute.id}")
    assert dispute_detail.status_code == 200
    assert dispute_detail.json()["dispute"]["transaction_id"] == str(dispute.transaction_id)
    assert dispute_detail.json()["dispute"]["transaction"]["amount"] == "75.00"

    assert client.get(f"/api/v1/approvals/{uuid.uuid4()}").status_code == 404


def test_card_block_and_unblock_approvals_execute_and_audit(monkeypatch) -> None:
    store = _InMemoryStore()
    client = _make_client(monkeypatch, store, current_user=_admin(store))
    block_request = store.card_requests[0]
    unblock_request = store.card_requests[1]

    approved = client.post(
        f"/api/v1/approvals/{block_request.id}/approve",
        json={"comment": "Verified with customer"},
    )
    assert approved.status_code == 200
    decision = approved.json()
    assert decision["decision"] == "APPROVED"
    assert decision["comment"] == "Verified with customer"
    assert decision["card_request_id"] == str(block_request.id)
    assert decision["reviewer_id"] == str(store.admin_id)

    assert store.card_active.status == CardStatus.BLOCKED
    assert block_request.status == CardRequestStatus.EXECUTED
    assert block_request.processed_at is not None
    assert store.approvals[0].decision == ApprovalDecision.APPROVED

    approved_unblock = client.post(f"/api/v1/approvals/{unblock_request.id}/approve")
    assert approved_unblock.status_code == 200
    assert store.card_blocked.status == CardStatus.ACTIVE
    assert unblock_request.status == CardRequestStatus.EXECUTED

    actions = {event["action"] for event in store.audit.events}
    assert {"APPROVAL_APPROVED", "CARD_BLOCKED", "CARD_UNBLOCKED"}.issubset(actions)
    approval_events = [
        e for e in store.audit.events if e["action"] == "APPROVAL_APPROVED"
    ]
    assert all("comment" not in (e["details"] or {}) for e in approval_events)
    assert all("reason" not in (e["details"] or {}) for e in approval_events)

    # Decided requests now appear as APPROVED in the filtered queue.
    approved_list = client.get("/api/v1/approvals?status=APPROVED&request_type=BLOCK")
    assert approved_list.status_code == 200
    assert approved_list.json()["total"] == 1
    assert approved_list.json()["items"][0]["id"] == str(block_request.id)
    assert approved_list.json()["items"][0]["decision"] == "APPROVED"


def test_card_rejection_requires_reason_and_preserves_card_state(monkeypatch) -> None:
    store = _InMemoryStore()
    client = _make_client(monkeypatch, store, current_user=_admin(store))
    block_request = store.card_requests[0]

    assert (
        client.post(f"/api/v1/approvals/{block_request.id}/reject", json={}).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/v1/approvals/{block_request.id}/reject",
            json={"comment": "   "},
        ).status_code
        == 422
    )

    rejected = client.post(
        f"/api/v1/approvals/{block_request.id}/reject",
        json={"reason": "Suspected fraudulent request"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["decision"] == "REJECTED"
    assert rejected.json()["comment"] == "Suspected fraudulent request"

    assert store.card_active.status == CardStatus.ACTIVE
    assert block_request.status == CardRequestStatus.REJECTED
    assert block_request.processed_at is not None
    assert store.approvals[0].decision == ApprovalDecision.REJECTED

    actions = {event["action"] for event in store.audit.events}
    assert {"APPROVAL_REJECTED", "CARD_REQUEST_REJECTED"}.issubset(actions)
    assert all(
        "Suspected fraudulent request" not in str(event["details"])
        for event in store.audit.events
    )


def test_dispute_approval_registers_without_financial_mutation(monkeypatch) -> None:
    store = _InMemoryStore()
    client = _make_client(monkeypatch, store, current_user=_admin(store))
    dispute = store.disputes[0]
    balance_before = store.account_balance

    approved = client.post(f"/api/v1/approvals/{dispute.id}/approve", json={})
    assert approved.status_code == 200
    assert approved.json()["dispute_id"] == str(dispute.id)

    assert dispute.status == DisputeStatus.REGISTERED
    assert dispute.resolved_at is None
    assert store.account_balance == balance_before
    assert store.transaction.status == TransactionStatus.COMPLETED
    assert store.transaction.amount == Decimal("75.00")
    assert store.approvals[0].decision == ApprovalDecision.APPROVED

    actions = {event["action"] for event in store.audit.events}
    assert {"APPROVAL_APPROVED", "DISPUTE_APPROVED"}.issubset(actions)


def test_dispute_rejection_is_terminal_and_audited(monkeypatch) -> None:
    store = _InMemoryStore()
    client = _make_client(monkeypatch, store, current_user=_admin(store))
    dispute = store.disputes[1]

    rejected = client.post(
        f"/api/v1/approvals/{dispute.id}/reject",
        json={"comment": "Insufficient evidence"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["decision"] == "REJECTED"

    assert dispute.status == DisputeStatus.REJECTED
    assert dispute.resolved_at is not None
    assert store.account_balance == Decimal("1000.00")
    assert store.approvals[0].decision == ApprovalDecision.REJECTED

    actions = {event["action"] for event in store.audit.events}
    assert {"APPROVAL_REJECTED", "DISPUTE_REJECTED"}.issubset(actions)


def test_invalid_duplicate_and_conflicting_decisions_return_409(monkeypatch) -> None:
    store = _InMemoryStore()
    client = _make_client(monkeypatch, store, current_user=_admin(store))
    block_request = store.card_requests[0]
    invalid_block = store.card_requests[2]

    first = client.post(f"/api/v1/approvals/{block_request.id}/approve", json={})
    assert first.status_code == 200

    duplicate = client.post(f"/api/v1/approvals/{block_request.id}/approve", json={})
    assert duplicate.status_code == 409
    duplicate_reject = client.post(
        f"/api/v1/approvals/{block_request.id}/reject", json={"comment": "Too late"}
    )
    assert duplicate_reject.status_code == 409

    # BLOCK request whose card is already BLOCKED cannot be approved.
    invalid = client.post(f"/api/v1/approvals/{invalid_block.id}/approve", json={})
    assert invalid.status_code == 409
    assert invalid_block.status == CardRequestStatus.PENDING_ADMIN_APPROVAL
    assert store.card_already_blocked.status == CardStatus.BLOCKED
    assert len(store.approvals) == 1


def test_approval_layers_have_no_fastapi_imports() -> None:
    """Approvals repository/service remain independent of FastAPI/Starlette."""
    import ast

    for fname in ("repository.py", "service.py"):
        path = BACKEND_DIR / "app" / "banking" / "approvals" / fname
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in {"fastapi", "starlette"}
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in {"fastapi", "starlette"}
