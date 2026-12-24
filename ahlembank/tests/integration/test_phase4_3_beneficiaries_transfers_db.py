"""Phase 4.3 PostgreSQL integration tests — Beneficiaries & Transfers workflows.

Uses real PostgreSQL transactions with join_transaction_mode="create_savepoint"
so service commits release savepoints and the outer test transaction ALWAYS rolls
back cleanly (zero data persisted in the test database).

Skipped cleanly when TEST_DATABASE_URL / DATABASE_URL is not configured.
"""

from __future__ import annotations

import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.dependencies import CurrentUserContext, get_current_user, get_db
from app.banking.accounts.models import Account, AccountStatus, AccountType
from app.banking.audit.models import AuditLog
from app.banking.transactions.models import Transaction, TransactionDirection
from app.banking.transfers.models import Transfer, TransferStatus
from app.identity.models import Customer, Role, RoleName, User
from app.main import create_app

TEST_DB_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL,
    reason="TEST_DATABASE_URL / DATABASE_URL not set; skipping live PostgreSQL tests.",
)


@pytest.fixture()
def pg_engine():
    engine = create_engine(TEST_DB_URL, future=True)
    yield engine
    engine.dispose()


@pytest.fixture()
def db_session(pg_engine):
    connection = pg_engine.connect()
    outer_tx = connection.begin()
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    try:
        yield session
    finally:
        session.close()
        if outer_tx.is_active:
            outer_tx.rollback()
        connection.close()


def _seed_customers_and_accounts(session: Session):
    suffix = uuid.uuid4().hex[:8]
    role = session.scalar(select(Role).where(Role.name == RoleName.BANKING_CLIENT))
    if role is None:
        role = Role(name=RoleName.BANKING_CLIENT, description="Retail client")
        session.add(role)
        session.flush()

    user_a = User(email=f"p43-a-{suffix}@example.test", password_hash="hash-a", role_id=role.id)
    user_b = User(email=f"p43-b-{suffix}@example.test", password_hash="hash-b", role_id=role.id)
    session.add_all([user_a, user_b])
    session.flush()

    cust_a = Customer(user_id=user_a.id, pdi=f"PDI-43A-{suffix}", first_name="A", last_name="Test")
    cust_b = Customer(user_id=user_b.id, pdi=f"PDI-43B-{suffix}", first_name="B", last_name="Test")
    session.add_all([cust_a, cust_b])
    session.flush()

    acc_a = Account(
        customer_id=cust_a.id,
        account_number=f"TN5943A{suffix}01",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("1000.00"),
        status=AccountStatus.ACTIVE,
    )
    acc_b = Account(
        customer_id=cust_b.id,
        account_number=f"TN5943B{suffix}01",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("300.00"),
        status=AccountStatus.ACTIVE,
    )
    session.add_all([acc_a, acc_b])
    session.commit()
    return {"user_a": user_a, "user_b": user_b, "cust_a": cust_a, "cust_b": cust_b, "acc_a": acc_a, "acc_b": acc_b, "suffix": suffix}


def _client_for(db_session: Session, user: User, customer: Customer) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: CurrentUserContext(
        user_id=user.id,
        role=RoleName.BANKING_CLIENT.value,
        pdi=customer.pdi,
        customer_id=customer.id,
    )
    return TestClient(app)


def test_beneficiaries_crud_duplicate_and_restrictions_pg(db_session: Session) -> None:
    data = _seed_customers_and_accounts(db_session)
    client_a = _client_for(db_session, data["user_a"], data["cust_a"])
    client_b = _client_for(db_session, data["user_b"], data["cust_b"])

    # Create internal beneficiary
    created = client_a.post(
        "/api/v1/beneficiaries",
        json={
            "name": "Bilel Internal",
            "bank_name": "AhlemBank",
            "account_number": data["acc_b"].account_number,
            "is_internal": True,
            "internal_account_id": str(data["acc_b"].id),
        },
    )
    assert created.status_code == 201
    ben_id = created.json()["id"]

    # Duplicate blocked -> 409
    dup = client_a.post(
        "/api/v1/beneficiaries",
        json={
            "name": "Bilel Dup",
            "bank_name": "AhlemBank",
            "account_number": data["acc_b"].account_number,
            "is_internal": True,
            "internal_account_id": str(data["acc_b"].id),
        },
    )
    assert dup.status_code == 409

    # Cross-customer access blocked -> 404
    assert client_b.get(f"/api/v1/beneficiaries/{ben_id}").status_code == 404
    assert client_b.delete(f"/api/v1/beneficiaries/{ben_id}").status_code == 404

    # Delete unreferenced beneficiary succeeds -> 204
    assert client_a.delete(f"/api/v1/beneficiaries/{ben_id}").status_code == 204


def test_internal_transfer_atomic_execution_idempotency_and_audit_pg(db_session: Session) -> None:
    data = _seed_customers_and_accounts(db_session)
    client_a = _client_for(db_session, data["user_a"], data["cust_a"])

    ben = client_a.post(
        "/api/v1/beneficiaries",
        json={
            "name": "Bilel Internal",
            "bank_name": "AhlemBank",
            "account_number": data["acc_b"].account_number,
            "is_internal": True,
            "internal_account_id": str(data["acc_b"].id),
        },
    ).json()

    prep = client_a.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(data["acc_a"].id),
            "beneficiary_id": ben["id"],
            "amount": "200.00",
            "currency": "TND",
            "idempotency_key": f"pg-idem-{data['suffix']}",
        },
    )
    assert prep.status_code == 201
    trf_id = uuid.UUID(prep.json()["id"])

    # No balance change or tx before confirmation
    db_session.refresh(data["acc_a"])
    db_session.refresh(data["acc_b"])
    assert data["acc_a"].balance == Decimal("1000.00")
    assert data["acc_b"].balance == Decimal("300.00")
    assert db_session.scalars(select(Transaction).where(Transaction.transfer_id == trf_id)).all() == []

    # Referenced beneficiary cannot be deleted
    assert client_a.delete(f"/api/v1/beneficiaries/{ben['id']}").status_code == 409

    confirm_body = {
        "confirmation_version": 1,
        "source_account_id": str(data["acc_a"].id),
        "beneficiary_id": ben["id"],
        "amount": "200.00",
        "currency": "TND",
    }
    exec_resp = client_a.post(f"/api/v1/transfers/{trf_id}/confirm", json=confirm_body)
    assert exec_resp.status_code == 200
    assert exec_resp.json()["status"] == "EXECUTED"

    db_session.refresh(data["acc_a"])
    db_session.refresh(data["acc_b"])
    assert data["acc_a"].balance == Decimal("800.00")
    assert data["acc_b"].balance == Decimal("500.00")

    txs = db_session.scalars(select(Transaction).where(Transaction.transfer_id == trf_id)).all()
    assert len(txs) == 2
    assert {tx.direction for tx in txs} == {TransactionDirection.DEBIT, TransactionDirection.CREDIT}

    # Repeated confirmation is strictly idempotent
    replay = client_a.post(f"/api/v1/transfers/{trf_id}/confirm", json=confirm_body)
    assert replay.status_code == 200
    assert replay.json()["status"] == "EXECUTED"
    db_session.refresh(data["acc_a"])
    assert data["acc_a"].balance == Decimal("800.00")
    assert len(db_session.scalars(select(Transaction).where(Transaction.transfer_id == trf_id)).all()) == 2

    # Audit trail recorded
    audit_actions = set(
        db_session.scalars(
            select(AuditLog.action).where(AuditLog.entity_id == str(trf_id))
        ).all()
    )
    assert {"TRANSFER_PREPARED", "TRANSFER_CONFIRMED", "TRANSFER_EXECUTED"}.issubset(audit_actions)


def test_external_transfer_and_rollback_on_failure_pg(db_session: Session, monkeypatch) -> None:
    data = _seed_customers_and_accounts(db_session)
    client_a = _client_for(db_session, data["user_a"], data["cust_a"])

    ext_ben = client_a.post(
        "/api/v1/beneficiaries",
        json={
            "name": "External Vendor",
            "bank_name": "ExternalBank",
            "account_number": f"TN59EXT{data['suffix']}",
            "is_internal": False,
        },
    ).json()

    trf = client_a.post(
        "/api/v1/transfers",
        json={
            "source_account_id": str(data["acc_a"].id),
            "beneficiary_id": ext_ben["id"],
            "amount": "150.00",
            "currency": "TND",
        },
    ).json()
    trf_id = uuid.UUID(trf["id"])

    # Simulate failure right after debit/transaction creation -> verify full rollback
    from app.banking.transfers.repository import TransferRepository

    original_add_tx = TransferRepository.add_transaction

    def _boom(self, transaction):
        raise RuntimeError("Simulated mid-execution DB failure")

    monkeypatch.setattr(TransferRepository, "add_transaction", _boom)
    with pytest.raises(RuntimeError):
        client_a.post(
            f"/api/v1/transfers/{trf_id}/confirm",
            json={
                "confirmation_version": 1,
                "source_account_id": str(data["acc_a"].id),
                "beneficiary_id": ext_ben["id"],
                "amount": "150.00",
                "currency": "TND",
            },
        )

    monkeypatch.setattr(TransferRepository, "add_transaction", original_add_tx)

    # Confirm complete rollback: balance untouched, status still PENDING, 0 transactions
    db_session.refresh(data["acc_a"])
    reloaded = db_session.scalar(select(Transfer).where(Transfer.id == trf_id))
    assert data["acc_a"].balance == Decimal("1000.00")
    assert reloaded.status == TransferStatus.PENDING_CLIENT_CONFIRMATION
    assert db_session.scalars(select(Transaction).where(Transaction.transfer_id == trf_id)).all() == []

    # Now execute cleanly -> exactly 1 DEBIT transaction
    ok = client_a.post(
        f"/api/v1/transfers/{trf_id}/confirm",
        json={
            "confirmation_version": 1,
            "source_account_id": str(data["acc_a"].id),
            "beneficiary_id": ext_ben["id"],
            "amount": "150.00",
            "currency": "TND",
        },
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "EXECUTED"
    db_session.refresh(data["acc_a"])
    assert data["acc_a"].balance == Decimal("850.00")
    txs = db_session.scalars(select(Transaction).where(Transaction.transfer_id == trf_id)).all()
    assert len(txs) == 1
    assert txs[0].direction == TransactionDirection.DEBIT
