"""Phase 4.4 unit tests — Cards & Disputes customer APIs, rules, and isolation."""

from __future__ import annotations

import ast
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
from app.banking.cards.models import (
    CardRequestStatus,
    CardRequestType,
    CardStatus,
    CardType,
)
from app.banking.disputes.models import DisputeStatus
from app.banking.transactions.models import TransactionStatus
from app.identity.models import RoleName
from app.main import create_app


class _FakeDB:
    def flush(self):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass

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


class _InMemoryStore:
    def __init__(self):
        self.now = datetime(2026, 12, 24, 16, 0, 0, tzinfo=timezone.utc)
        self.user_a = uuid.uuid4()
        self.user_b = uuid.uuid4()
        self.cust_a = uuid.uuid4()
        self.cust_b = uuid.uuid4()
        self.acc_a = SimpleNamespace(id=uuid.uuid4(), customer_id=self.cust_a)
        self.acc_b = SimpleNamespace(id=uuid.uuid4(), customer_id=self.cust_b)
        self.accounts = {self.acc_a.id: self.acc_a, self.acc_b.id: self.acc_b}

        self.card_a_active = SimpleNamespace(
            id=uuid.uuid4(),
            account_id=self.acc_a.id,
            masked_number="**** **** **** 1234",
            card_type=CardType.DEBIT,
            expiration_month=12,
            expiration_year=2030,
            status=CardStatus.ACTIVE,
            created_at=self.now,
            updated_at=self.now,
        )
        self.card_a_blocked = SimpleNamespace(
            id=uuid.uuid4(),
            account_id=self.acc_a.id,
            masked_number="**** **** **** 5678",
            card_type=CardType.PREPAID,
            expiration_month=6,
            expiration_year=2029,
            status=CardStatus.BLOCKED,
            created_at=self.now,
            updated_at=self.now,
        )
        self.card_b = SimpleNamespace(
            id=uuid.uuid4(),
            account_id=self.acc_b.id,
            masked_number="**** **** **** 9999",
            card_type=CardType.CREDIT,
            expiration_month=1,
            expiration_year=2031,
            status=CardStatus.ACTIVE,
            created_at=self.now,
            updated_at=self.now,
        )
        self.cards = {
            c.id: c for c in (self.card_a_active, self.card_a_blocked, self.card_b)
        }
        self.card_requests = []

        self.tx_a_completed = SimpleNamespace(
            id=uuid.uuid4(),
            account_id=self.acc_a.id,
            amount=Decimal("120.00"),
            status=TransactionStatus.COMPLETED,
        )
        self.tx_a_pending = SimpleNamespace(
            id=uuid.uuid4(),
            account_id=self.acc_a.id,
            amount=Decimal("50.00"),
            status=TransactionStatus.PENDING,
        )
        self.tx_b_completed = SimpleNamespace(
            id=uuid.uuid4(),
            account_id=self.acc_b.id,
            amount=Decimal("300.00"),
            status=TransactionStatus.COMPLETED,
        )
        self.transactions = {
            t.id: t
            for t in (self.tx_a_completed, self.tx_a_pending, self.tx_b_completed)
        }
        self.disputes = []
        self.db = _FakeDB()
        self.audit = _FakeAuditRepo()

    def card_repo(self):
        store = self

        class _Repo:
            def list_by_customer(self, customer_id):
                return [
                    c
                    for c in store.cards.values()
                    if store.accounts[c.account_id].customer_id == customer_id
                ]

            def get_by_id_for_customer(self, card_id, customer_id):
                c = store.cards.get(card_id)
                if c and store.accounts[c.account_id].customer_id == customer_id:
                    return c
                return None

            def get_by_id_for_customer_for_update(self, card_id, customer_id):
                return self.get_by_id_for_customer(card_id, customer_id)

            def has_open_request(self, card_id):
                open_states = {
                    CardRequestStatus.REQUESTED,
                    CardRequestStatus.PENDING_ADMIN_APPROVAL,
                    CardRequestStatus.APPROVED,
                }
                return any(
                    r.card_id == card_id and r.status in open_states
                    for r in store.card_requests
                )

            def add_request(self, req):
                if getattr(req, "id", None) is None:
                    req.id = uuid.uuid4()
                req.created_at = store.now
                req.updated_at = store.now
                req.processed_at = None
                store.card_requests.append(req)
                return req

        return _Repo()

    def dispute_repo(self):
        store = self

        class _Repo:
            def list_for_customer(
                self, *, customer_id, transaction_id=None, status=None, page=1, page_size=20
            ):
                rows = [d for d in store.disputes if d.customer_id == customer_id]
                if transaction_id is not None:
                    rows = [d for d in rows if d.transaction_id == transaction_id]
                if status is not None:
                    rows = [d for d in rows if d.status == status]
                rows.sort(key=lambda d: (d.created_at, d.id), reverse=True)
                start = (page - 1) * page_size
                return rows[start : start + page_size], len(rows)

            def get_by_id_for_customer(self, dispute_id, customer_id):
                return next(
                    (
                        d
                        for d in store.disputes
                        if d.id == dispute_id and d.customer_id == customer_id
                    ),
                    None,
                )

            def get_transaction_for_customer_for_update(self, tx_id, customer_id):
                tx = store.transactions.get(tx_id)
                if tx and store.accounts[tx.account_id].customer_id == customer_id:
                    return tx
                return None

            def has_active_dispute_for_transaction(self, tx_id):
                active = {
                    DisputeStatus.DRAFT,
                    DisputeStatus.PENDING_ADMIN_APPROVAL,
                    DisputeStatus.APPROVED,
                    DisputeStatus.REGISTERED,
                }
                return any(
                    d.transaction_id == tx_id and d.status in active
                    for d in store.disputes
                )

            def add(self, dispute):
                if getattr(dispute, "id", None) is None:
                    dispute.id = uuid.uuid4()
                dispute.created_at = store.now
                dispute.updated_at = store.now
                dispute.resolved_at = None
                store.disputes.append(dispute)
                return dispute

        return _Repo()


def _make_client(monkeypatch, store: _InMemoryStore, current_user: CurrentUserContext | None):
    from app.banking.cards import router as cards_router
    from app.banking.disputes import router as disputes_router

    monkeypatch.setattr(cards_router, "CardRepository", lambda _db: store.card_repo())
    monkeypatch.setattr(cards_router, "AuditRepository", lambda _db: store.audit)
    monkeypatch.setattr(disputes_router, "DisputeRepository", lambda _db: store.dispute_repo())
    monkeypatch.setattr(disputes_router, "AuditRepository", lambda _db: store.audit)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: store.db
    if current_user is not None:
        app.dependency_overrides[get_current_user] = lambda: current_user
    return TestClient(app)


def test_layers_have_no_fastapi_imports() -> None:
    """Cards and Disputes repositories/services stay independent of FastAPI/Starlette."""
    for domain in ("cards", "disputes"):
        for fname in ("repository.py", "service.py"):
            path = BACKEND_DIR / "app" / "banking" / domain / fname
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert alias.name.split(".")[0] not in {"fastapi", "starlette"}
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert node.module.split(".")[0] not in {"fastapi", "starlette"}


def test_cards_and_disputes_fail_closed_unauthenticated(monkeypatch) -> None:
    store = _InMemoryStore()
    client = _make_client(monkeypatch, store, current_user=None)
    assert client.get("/api/v1/cards").status_code == 401
    assert client.get(f"/api/v1/cards/{store.card_a_active.id}").status_code == 401
    assert client.post(f"/api/v1/cards/{store.card_a_active.id}/requests", json={}).status_code == 401
    assert client.get("/api/v1/disputes").status_code == 401
    assert client.post("/api/v1/disputes", json={}).status_code == 401


def test_cards_ownership_validation_and_requests(monkeypatch) -> None:
    store = _InMemoryStore()
    user_a = CurrentUserContext(
        user_id=store.user_a,
        role=RoleName.BANKING_CLIENT.value,
        pdi="PDI-A",
        customer_id=store.cust_a,
    )
    client = _make_client(monkeypatch, store, current_user=user_a)

    # List returns only Customer A's masked cards
    listed = client.get("/api/v1/cards")
    assert listed.status_code == 200
    assert listed.json()["total"] == 2
    assert all(c["masked_number"].startswith("**** **** **** ") for c in listed.json()["items"])

    # Cross-customer card access -> 404
    assert client.get(f"/api/v1/cards/{store.card_b.id}").status_code == 404
    assert (
        client.post(
            f"/api/v1/cards/{store.card_b.id}/requests",
            json={"request_type": "BLOCK", "reason": "Unauthorized attempt"},
        ).status_code
        == 404
    )

    # Invalid operations: UNBLOCK on ACTIVE, BLOCK on BLOCKED -> 409
    assert (
        client.post(
            f"/api/v1/cards/{store.card_a_active.id}/requests",
            json={"request_type": "UNBLOCK", "reason": "Not blocked"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/v1/cards/{store.card_a_blocked.id}/requests",
            json={"request_type": "BLOCK", "reason": "Already blocked"},
        ).status_code
        == 409
    )

    # Blank reason -> 422
    assert (
        client.post(
            f"/api/v1/cards/{store.card_a_active.id}/requests",
            json={"request_type": "BLOCK", "reason": "   "},
        ).status_code
        == 422
    )

    # Valid BLOCK request persisted as PENDING_ADMIN_APPROVAL; card status unchanged
    created = client.post(
        f"/api/v1/cards/{store.card_a_active.id}/requests",
        json={"request_type": "BLOCK", "reason": "Card misplaced"},
    )
    assert created.status_code == 201
    assert created.json()["status"] == CardRequestStatus.PENDING_ADMIN_APPROVAL.value
    assert store.card_a_active.status == CardStatus.ACTIVE

    # Duplicate pending request blocked -> 409
    dup = client.post(
        f"/api/v1/cards/{store.card_a_active.id}/requests",
        json={"request_type": "BLOCK", "reason": "Second attempt"},
    )
    assert dup.status_code == 409

    # Audit event recorded without free-text reason
    card_events = [e for e in store.audit.events if e["action"] == "CARD_REQUEST_CREATED"]
    assert len(card_events) == 1
    assert "reason" not in card_events[0]["details"]


def test_disputes_validation_ownership_and_duplicate_prevention(monkeypatch) -> None:
    store = _InMemoryStore()
    user_a = CurrentUserContext(
        user_id=store.user_a,
        role=RoleName.BANKING_CLIENT.value,
        pdi="PDI-A",
        customer_id=store.cust_a,
    )
    user_b = CurrentUserContext(
        user_id=store.user_b,
        role=RoleName.BANKING_CLIENT.value,
        pdi="PDI-B",
        customer_id=store.cust_b,
    )
    client_a = _make_client(monkeypatch, store, current_user=user_a)

    # Cross-customer transaction -> 404
    assert (
        client_a.post(
            "/api/v1/disputes",
            json={
                "transaction_id": str(store.tx_b_completed.id),
                "reason": "Fraud",
                "description": "Not my transaction",
            },
        ).status_code
        == 404
    )

    # Non-COMPLETED transaction -> 422
    assert (
        client_a.post(
            "/api/v1/disputes",
            json={
                "transaction_id": str(store.tx_a_pending.id),
                "reason": "Wrong amount",
                "description": "Still pending",
            },
        ).status_code
        == 422
    )

    # Blank reason / description -> 422
    assert (
        client_a.post(
            "/api/v1/disputes",
            json={
                "transaction_id": str(store.tx_a_completed.id),
                "reason": "  ",
                "description": "Valid description",
            },
        ).status_code
        == 422
    )

    # Valid dispute created as PENDING_ADMIN_APPROVAL
    created = client_a.post(
        "/api/v1/disputes",
        json={
            "transaction_id": str(store.tx_a_completed.id),
            "reason": "Unrecognized charge",
            "description": "I did not authorize this card payment.",
        },
    )
    assert created.status_code == 201
    dispute_id = created.json()["id"]
    assert created.json()["status"] == DisputeStatus.PENDING_ADMIN_APPROVAL.value
    assert created.json()["resolved_at"] is None

    # Duplicate active dispute -> 409
    dup = client_a.post(
        "/api/v1/disputes",
        json={
            "transaction_id": str(store.tx_a_completed.id),
            "reason": "Duplicate",
            "description": "Trying again",
        },
    )
    assert dup.status_code == 409

    # Customer A can list and retrieve own dispute
    assert client_a.get("/api/v1/disputes").json()["total"] == 1
    assert client_a.get(f"/api/v1/disputes/{dispute_id}").status_code == 200

    # Customer B cannot access Customer A's dispute -> 404
    client_b = _make_client(monkeypatch, store, current_user=user_b)
    assert client_b.get(f"/api/v1/disputes/{dispute_id}").status_code == 404
    assert client_b.get("/api/v1/disputes").json()["total"] == 0

    # Audit event recorded without free-text description
    disp_events = [e for e in store.audit.events if e["action"] == "DISPUTE_CREATED"]
    assert len(disp_events) == 1
    assert "description" not in disp_events[0]["details"]


def test_no_direct_execution_or_refund_endpoints_exist() -> None:
    """Sensitive execution/refund operations must remain behind Phase 4.5 approvals."""
    app = create_app()
    paths = set(app.openapi()["paths"].keys())
    forbidden_fragments = ("/refund", "/adjustment", "/execute", "/block", "/unblock")
    assert not any(
        fragment in path
        for path in paths
        for fragment in forbidden_fragments
    )
