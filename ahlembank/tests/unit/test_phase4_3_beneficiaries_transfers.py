"""Phase 4.3 unit tests — Beneficiaries, Transfers, state machine, verification & security."""

from __future__ import annotations

import ast
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.dependencies import CurrentUserContext, get_current_user, get_db
from app.banking.accounts.models import AccountStatus, AccountType
from app.banking.transactions.models import TransactionDirection, TransactionStatus, TransactionType
from app.banking.transfers.models import TransferStatus
from app.banking.transfers.schemas import TransferConfirmRequest
from app.banking.transfers.verification import (
    calculate_available_balance,
    mask_account_number,
    validate_transfer_transition,
    verify_confirmation_binding,
    verify_sufficient_balance,
)
from app.core.exceptions import ConflictError, ValidationError
from app.identity.models import RoleName
from app.main import create_app


class _FakeDB:
    def __init__(self):
        self.committed = 0
        self.rolled_back = 0
        self.in_tx = True

    def flush(self):
        pass

    def commit(self):
        self.committed += 1
        self.in_tx = False

    def rollback(self):
        self.rolled_back += 1
        self.in_tx = False

    def refresh(self, _obj):
        pass

    def in_transaction(self):
        return self.in_tx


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
        self.now = datetime(2026, 12, 24, 15, 0, 0, tzinfo=timezone.utc)
        self.user_a = uuid.uuid4()
        self.user_b = uuid.uuid4()
        self.cust_a = uuid.uuid4()
        self.cust_b = uuid.uuid4()

        self.accounts = {
            "a1": SimpleNamespace(
                id=uuid.uuid4(),
                customer_id=self.cust_a,
                account_number="TN59000100010001",
                account_type=AccountType.CHECKING,
                currency="TND",
                balance=Decimal("1000.00"),
                allow_overdraft=False,
                overdraft_limit=Decimal("0.00"),
                status=AccountStatus.ACTIVE,
            ),
            "b1": SimpleNamespace(
                id=uuid.uuid4(),
                customer_id=self.cust_b,
                account_number="TN59000200020002",
                account_type=AccountType.CHECKING,
                currency="TND",
                balance=Decimal("250.00"),
                allow_overdraft=False,
                overdraft_limit=Decimal("0.00"),
                status=AccountStatus.ACTIVE,
            ),
        }
        self.beneficiaries = {}
        self.transfers = {}
        self.transactions = []
        self.db = _FakeDB()
        self.audit = _FakeAuditRepo()

    def make_beneficiary_repo(self):
        store = self

        class _Repo:
            def list_by_customer(self, customer_id):
                return [b for b in store.beneficiaries.values() if b.customer_id == customer_id]

            def get_by_id_for_customer(self, beneficiary_id, customer_id):
                b = store.beneficiaries.get(beneficiary_id)
                return b if b and b.customer_id == customer_id else None

            def get_duplicate(self, *, customer_id, account_number, bank_name):
                return next(
                    (
                        b
                        for b in store.beneficiaries.values()
                        if b.customer_id == customer_id
                        and b.account_number == account_number
                        and b.bank_name == bank_name
                    ),
                    None,
                )

            def get_account_by_id(self, account_id):
                return next((a for a in store.accounts.values() if a.id == account_id), None)

            def has_transfers(self, beneficiary_id):
                return any(t.beneficiary_id == beneficiary_id for t in store.transfers.values())

            def add(self, beneficiary):
                if getattr(beneficiary, "id", None) is None:
                    beneficiary.id = uuid.uuid4()
                beneficiary.created_at = store.now
                beneficiary.updated_at = store.now
                store.beneficiaries[beneficiary.id] = beneficiary
                return beneficiary

            def delete(self, beneficiary):
                store.beneficiaries.pop(beneficiary.id, None)

        return _Repo()

    def make_transfer_repo(self):
        store = self

        class _Repo:
            def list_for_customer(
                self, *, customer_id, source_account_id=None, beneficiary_id=None,
                status=None, page=1, page_size=20,
            ):
                rows = [t for t in store.transfers.values() if t.customer_id == customer_id]
                if source_account_id:
                    rows = [t for t in rows if t.source_account_id == source_account_id]
                if beneficiary_id:
                    rows = [t for t in rows if t.beneficiary_id == beneficiary_id]
                if status:
                    rows = [t for t in rows if t.status == status]
                rows.sort(key=lambda t: (t.created_at, t.id), reverse=True)
                start = (page - 1) * page_size
                return rows[start : start + page_size], len(rows)

            def get_by_id_for_customer(self, transfer_id, customer_id):
                t = store.transfers.get(transfer_id)
                return t if t and t.customer_id == customer_id else None

            def get_by_id_for_customer_for_update(self, transfer_id, customer_id):
                return self.get_by_id_for_customer(transfer_id, customer_id)

            def get_by_idempotency_key(self, key):
                return next((t for t in store.transfers.values() if t.idempotency_key == key), None)

            def get_account_for_customer(self, account_id, customer_id):
                return next(
                    (a for a in store.accounts.values() if a.id == account_id and a.customer_id == customer_id),
                    None,
                )

            def get_account_by_id(self, account_id):
                return next((a for a in store.accounts.values() if a.id == account_id), None)

            def lock_accounts_by_ids(self, account_ids):
                return {
                    a.id: a for a in store.accounts.values() if a.id in set(account_ids)
                }

            def get_beneficiary_for_customer(self, beneficiary_id, customer_id):
                b = store.beneficiaries.get(beneficiary_id)
                return b if b and b.customer_id == customer_id else None

            def add_transfer(self, transfer):
                if getattr(transfer, "id", None) is None:
                    transfer.id = uuid.uuid4()
                transfer.created_at = store.now
                transfer.updated_at = store.now
                store.transfers[transfer.id] = transfer
                return transfer

            def add_transaction(self, tx):
                store.transactions.append(tx)
                return tx

        return _Repo()


def _make_client(monkeypatch, store: _InMemoryStore, current_user: CurrentUserContext | None):
    from app.banking.transfers import router as tr_router

    monkeypatch.setattr(tr_router, "BeneficiaryRepository", lambda _db: store.make_beneficiary_repo())
    monkeypatch.setattr(tr_router, "TransferRepository", lambda _db: store.make_transfer_repo())
    monkeypatch.setattr(tr_router, "AuditRepository", lambda _db: store.audit)

    app = create_app()
    app.dependency_overrides[get_db] = lambda: store.db
    if current_user is not None:
        app.dependency_overrides[get_current_user] = lambda: current_user
    return TestClient(app)


def test_transfer_verification_rules_and_state_machine() -> None:
    """Verify deterministic state transitions, overdraft math, and confirmation binding."""
    # Valid transitions
    validate_transfer_transition(TransferStatus.DRAFT, TransferStatus.PENDING_CLIENT_CONFIRMATION)
    validate_transfer_transition(TransferStatus.PENDING_CLIENT_CONFIRMATION, TransferStatus.CONFIRMED)
    validate_transfer_transition(TransferStatus.CONFIRMED, TransferStatus.EXECUTED)
    validate_transfer_transition(TransferStatus.PENDING_CLIENT_CONFIRMATION, TransferStatus.CANCELLED)

    # Forbidden shortcuts & terminal exits
    with pytest.raises(ConflictError):
        validate_transfer_transition(TransferStatus.DRAFT, TransferStatus.EXECUTED)
    with pytest.raises(ConflictError):
        validate_transfer_transition(TransferStatus.CANCELLED, TransferStatus.CONFIRMED)
    with pytest.raises(ConflictError):
        validate_transfer_transition(TransferStatus.EXPIRED, TransferStatus.CONFIRMED)
    with pytest.raises(ConflictError):
        validate_transfer_transition(TransferStatus.EXECUTED, TransferStatus.CANCELLED)

    # Overdraft calculation
    no_od = SimpleNamespace(balance=Decimal("100.00"), allow_overdraft=False, overdraft_limit=Decimal("0.00"))
    with_od = SimpleNamespace(balance=Decimal("100.00"), allow_overdraft=True, overdraft_limit=Decimal("50.00"))
    assert calculate_available_balance(no_od) == Decimal("100.00")
    assert calculate_available_balance(with_od) == Decimal("150.00")
    verify_sufficient_balance(with_od, Decimal("150.00"))
    with pytest.raises(ValidationError):
        verify_sufficient_balance(no_od, Decimal("100.01"))

    # Confirmation binding check
    transfer = SimpleNamespace(
        confirmation_version=1,
        source_account_id=uuid.uuid4(),
        beneficiary_id=uuid.uuid4(),
        amount=Decimal("200.00"),
        currency="TND",
    )
    ok = TransferConfirmRequest(
        confirmation_version=1,
        source_account_id=transfer.source_account_id,
        beneficiary_id=transfer.beneficiary_id,
        amount=Decimal("200.00"),
        currency="TND",
    )
    verify_confirmation_binding(transfer, ok)
    tampered = ok.model_copy(update={"amount": Decimal("201.00")})
    with pytest.raises(ConflictError):
        verify_confirmation_binding(transfer, tampered)

    assert mask_account_number("TN59000100019999") == "***9999"


def test_layers_have_no_fastapi_imports() -> None:
    """Repository, service, and verification modules remain framework-agnostic."""
    for name in ("repository.py", "service.py", "verification.py"):
        path = BACKEND_DIR / "app" / "banking" / "transfers" / name
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in {"fastapi", "starlette"}
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in {"fastapi", "starlette"}


def test_beneficiaries_and_transfers_fail_closed_unauthenticated(monkeypatch) -> None:
    """All endpoints fail closed with 401 when unauthenticated."""
    store = _InMemoryStore()
    client = _make_client(monkeypatch, store, current_user=None)
    assert client.get("/api/v1/beneficiaries").status_code == 401
    assert client.post("/api/v1/beneficiaries", json={}).status_code == 401
    assert client.get("/api/v1/transfers").status_code == 401
    assert client.post("/api/v1/transfers", json={}).status_code == 401


def test_full_internal_and_external_transfer_workflow(monkeypatch) -> None:
    """Prepare -> verify no mutation -> confirm -> execute atomically -> idempotent replay."""
    store = _InMemoryStore()
    user_a = CurrentUserContext(
        user_id=store.user_a,
        role=RoleName.BANKING_CLIENT.value,
        pdi="PDI-A",
        customer_id=store.cust_a,
    )
    client = _make_client(monkeypatch, store, current_user=user_a)

    # Create internal beneficiary pointing to Customer B's account
    int_ben = client.post(
        "/api/v1/beneficiaries",
        json={
            "name": "Bilel",
            "bank_name": "AhlemBank",
            "account_number": store.accounts["b1"].account_number,
            "is_internal": True,
            "internal_account_id": str(store.accounts["b1"].id),
        },
    )
    assert int_ben.status_code == 201
    int_ben_id = int_ben.json()["id"]

    # Duplicate beneficiary -> 409
    dup = client.post(
        "/api/v1/beneficiaries",
        json={
            "name": "Bilel Dup",
            "bank_name": "AhlemBank",
            "account_number": store.accounts["b1"].account_number,
            "is_internal": True,
            "internal_account_id": str(store.accounts["b1"].id),
        },
    )
    assert dup.status_code == 409

    # Create external beneficiary
    ext_ben = client.post(
        "/api/v1/beneficiaries",
        json={
            "name": "External Co",
            "bank_name": "OtherBank",
            "account_number": "TN59999988887777",
            "is_internal": False,
        },
    )
    assert ext_ben.status_code == 201
    ext_ben_id = ext_ben.json()["id"]

    # External beneficiary with internal_account_id -> 422
    bad_ext = client.post(
        "/api/v1/beneficiaries",
        json={
            "name": "Bad Ext",
            "bank_name": "OtherBank",
            "account_number": "TN59000011112222",
            "is_internal": False,
            "internal_account_id": str(store.accounts["b1"].id),
        },
    )
    assert bad_ext.status_code == 422

    # Prepare internal transfer of 200.00 TND
    prep = client.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": int_ben_id,
            "amount": "200.00",
            "currency": "TND",
            "description": "Rent share",
            "idempotency_key": "idem-internal-001",
        },
    )
    assert prep.status_code == 201
    trf = prep.json()
    assert trf["status"] == "PENDING_CLIENT_CONFIRMATION"
    # Preparation MUST NOT move funds or create transactions
    assert store.accounts["a1"].balance == Decimal("1000.00")
    assert store.accounts["b1"].balance == Decimal("250.00")
    assert len(store.transactions) == 0

    # Idempotent preparation replay returns same transfer
    prep_replay = client.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": int_ben_id,
            "amount": "200.00",
            "currency": "TND",
            "idempotency_key": "idem-internal-001",
        },
    )
    assert prep_replay.status_code == 201
    assert prep_replay.json()["id"] == trf["id"]

    # Referenced beneficiary cannot be deleted -> 409
    assert client.delete(f"/api/v1/beneficiaries/{int_ben_id}").status_code == 409

    # Tampered confirmation amount -> 409
    bad_confirm = client.post(
        f"/api/v1/transfers/{trf['id']}/confirm",
        json={
            "confirmation_version": 1,
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": int_ben_id,
            "amount": "999.00",
            "currency": "TND",
        },
    )
    assert bad_confirm.status_code == 409
    assert store.accounts["a1"].balance == Decimal("1000.00")

    # Valid confirmation executes atomically
    confirm_payload = {
        "confirmation_version": 1,
        "source_account_id": str(store.accounts["a1"].id),
        "beneficiary_id": int_ben_id,
        "amount": "200.00",
        "currency": "TND",
    }
    exec_resp = client.post(f"/api/v1/transfers/{trf['id']}/confirm", json=confirm_payload)
    assert exec_resp.status_code == 200
    assert exec_resp.json()["status"] == "EXECUTED"
    assert store.accounts["a1"].balance == Decimal("800.00")
    assert store.accounts["b1"].balance == Decimal("450.00")
    assert len(store.transactions) == 2
    assert {tx.direction for tx in store.transactions} == {
        TransactionDirection.DEBIT,
        TransactionDirection.CREDIT,
    }
    assert all(tx.transaction_type == TransactionType.TRANSFER for tx in store.transactions)
    assert all(tx.status == TransactionStatus.COMPLETED for tx in store.transactions)

    # Repeated identical confirmation is idempotent (no second debit, no extra tx)
    replay = client.post(f"/api/v1/transfers/{trf['id']}/confirm", json=confirm_payload)
    assert replay.status_code == 200
    assert replay.json()["status"] == "EXECUTED"
    assert store.accounts["a1"].balance == Decimal("800.00")
    assert store.accounts["b1"].balance == Decimal("450.00")
    assert len(store.transactions) == 2

    # External transfer creates DEBIT only (no credit entry)
    ext_prep = client.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": ext_ben_id,
            "amount": "100.00",
            "currency": "TND",
        },
    ).json()
    ext_exec = client.post(
        f"/api/v1/transfers/{ext_prep['id']}/confirm",
        json={
            "confirmation_version": 1,
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": ext_ben_id,
            "amount": "100.00",
            "currency": "TND",
        },
    )
    assert ext_exec.status_code == 200
    assert store.accounts["a1"].balance == Decimal("700.00")
    assert len(store.transactions) == 3
    assert store.transactions[-1].direction == TransactionDirection.DEBIT

    # Cancel already executed -> 409
    assert client.post(f"/api/v1/transfers/{trf['id']}/cancel").status_code == 409

    # Verify audit events recorded
    actions = {e["action"] for e in store.audit.events}
    assert {
        "BENEFICIARY_CREATED",
        "TRANSFER_PREPARED",
        "TRANSFER_CONFIRMED",
        "TRANSFER_EXECUTED",
    }.issubset(actions)


def test_cancel_expired_insufficient_balance_and_self_transfer(monkeypatch) -> None:
    """Validate cancellation, expiry, insufficient balance, and self-transfer rejection."""
    store = _InMemoryStore()
    user_a = CurrentUserContext(
        user_id=store.user_a,
        role=RoleName.BANKING_CLIENT.value,
        pdi="PDI-A",
        customer_id=store.cust_a,
    )
    client = _make_client(monkeypatch, store, current_user=user_a)

    # Self-beneficiary pointing to A's own account -> transfer rejected
    self_ben = client.post(
        "/api/v1/beneficiaries",
        json={
            "name": "Self",
            "bank_name": "AhlemBank",
            "account_number": store.accounts["a1"].account_number,
            "is_internal": True,
            "internal_account_id": str(store.accounts["a1"].id),
        },
    ).json()
    same_trf = client.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": self_ben["id"],
            "amount": "50.00",
            "currency": "TND",
        },
    )
    assert same_trf.status_code == 422

    # External beneficiary for balance/cancel/expiry checks
    ext_ben = client.post(
        "/api/v1/beneficiaries",
        json={
            "name": "Vendor",
            "bank_name": "ExtBank",
            "account_number": "TN59123456789012",
            "is_internal": False,
        },
    ).json()

    # Insufficient balance -> 422
    over = client.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": ext_ben["id"],
            "amount": "5000.00",
            "currency": "TND",
        },
    )
    assert over.status_code == 422

    # Zero/negative amount -> 422
    zero = client.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": ext_ben["id"],
            "amount": "0.00",
            "currency": "TND",
        },
    )
    assert zero.status_code == 422

    # Prepare & cancel -> cancelled transfer cannot be confirmed
    trf = client.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": ext_ben["id"],
            "amount": "50.00",
            "currency": "TND",
        },
    ).json()
    cancelled = client.post(f"/api/v1/transfers/{trf['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "CANCELLED"
    confirm_cancelled = client.post(
        f"/api/v1/transfers/{trf['id']}/confirm",
        json={
            "confirmation_version": 1,
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": ext_ben["id"],
            "amount": "50.00",
            "currency": "TND",
        },
    )
    assert confirm_cancelled.status_code == 409

    # Expired transfer -> 409 and status updated to EXPIRED
    trf2 = client.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": ext_ben["id"],
            "amount": "25.00",
            "currency": "TND",
        },
    ).json()
    store.transfers[uuid.UUID(trf2["id"])].expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    exp_resp = client.post(
        f"/api/v1/transfers/{trf2['id']}/confirm",
        json={
            "confirmation_version": 1,
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": ext_ben["id"],
            "amount": "25.00",
            "currency": "TND",
        },
    )
    assert exp_resp.status_code == 409
    assert store.transfers[uuid.UUID(trf2["id"])].status == TransferStatus.EXPIRED


def test_cross_customer_isolation_beneficiaries_and_transfers(monkeypatch) -> None:
    """Customer B cannot read, delete, confirm, or cancel Customer A's records."""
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
    ben_a = client_a.post(
        "/api/v1/beneficiaries",
        json={
            "name": "A Ben",
            "bank_name": "ExtBank",
            "account_number": "TN59777766665555",
            "is_internal": False,
        },
    ).json()
    trf_a = client_a.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(store.accounts["a1"].id),
            "beneficiary_id": ben_a["id"],
            "amount": "75.00",
            "currency": "TND",
        },
    ).json()

    client_b = _make_client(monkeypatch, store, current_user=user_b)
    assert client_b.get(f"/api/v1/beneficiaries/{ben_a['id']}").status_code == 404
    assert client_b.delete(f"/api/v1/beneficiaries/{ben_a['id']}").status_code == 404
    assert client_b.get(f"/api/v1/transfers/{trf_a['id']}").status_code == 404
    assert client_b.post(f"/api/v1/transfers/{trf_a['id']}/cancel").status_code == 404
    assert (
        client_b.post(
            f"/api/v1/transfers/{trf_a['id']}/confirm",
            json={
                "confirmation_version": 1,
                "source_account_id": str(store.accounts["a1"].id),
                "beneficiary_id": ben_a["id"],
                "amount": "75.00",
                "currency": "TND",
            },
        ).status_code
        == 404
    )
    # Customer B cannot prepare transfer using Customer A's source account
    assert (
        client_b.post(
            "/api/v1/transfers",
            json={
                "source_account_id": str(store.accounts["a1"].id),
                "beneficiary_id": ben_a["id"],
                "amount": "10.00",
                "currency": "TND",
            },
        ).status_code
        == 404
    )
