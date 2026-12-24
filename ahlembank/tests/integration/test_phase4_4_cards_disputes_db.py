"""Phase 4.4 PostgreSQL integration tests — Cards & Disputes customer workflows.

Uses join_transaction_mode="create_savepoint" so service commits release savepoints
and the outer transaction ALWAYS rolls back cleanly.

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
from app.banking.cards.models import Card, CardRequest, CardRequestStatus, CardStatus, CardType
from app.banking.disputes.models import Dispute, DisputeStatus
from app.banking.transactions.models import (
    Transaction,
    TransactionDirection,
    TransactionStatus,
    TransactionType,
)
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


def _seed_cards_and_transactions(session: Session):
    suffix = uuid.uuid4().hex[:8]
    role = session.scalar(select(Role).where(Role.name == RoleName.BANKING_CLIENT))
    if role is None:
        role = Role(name=RoleName.BANKING_CLIENT, description="Retail client")
        session.add(role)
        session.flush()

    user_a = User(email=f"p44-a-{suffix}@example.test", password_hash="hash-a", role_id=role.id)
    user_b = User(email=f"p44-b-{suffix}@example.test", password_hash="hash-b", role_id=role.id)
    session.add_all([user_a, user_b])
    session.flush()

    cust_a = Customer(user_id=user_a.id, pdi=f"PDI-44A-{suffix}", first_name="A", last_name="Test")
    cust_b = Customer(user_id=user_b.id, pdi=f"PDI-44B-{suffix}", first_name="B", last_name="Test")
    session.add_all([cust_a, cust_b])
    session.flush()

    acc_a = Account(
        customer_id=cust_a.id,
        account_number=f"TN5944A{suffix}01",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("1000.00"),
        status=AccountStatus.ACTIVE,
    )
    acc_b = Account(
        customer_id=cust_b.id,
        account_number=f"TN5944B{suffix}01",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("500.00"),
        status=AccountStatus.ACTIVE,
    )
    session.add_all([acc_a, acc_b])
    session.flush()

    card_a = Card(
        account_id=acc_a.id,
        masked_number="**** **** **** 1234",
        card_type=CardType.DEBIT,
        expiration_month=12,
        expiration_year=2030,
        status=CardStatus.ACTIVE,
    )
    card_b = Card(
        account_id=acc_b.id,
        masked_number="**** **** **** 9876",
        card_type=CardType.CREDIT,
        expiration_month=6,
        expiration_year=2029,
        status=CardStatus.ACTIVE,
    )
    tx_a_ok = Transaction(
        account_id=acc_a.id,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("75.00"),
        currency="TND",
        description="Merchant charge A",
        status=TransactionStatus.COMPLETED,
    )
    tx_a_pending = Transaction(
        account_id=acc_a.id,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("30.00"),
        currency="TND",
        description="Pending charge A",
        status=TransactionStatus.PENDING,
    )
    tx_b_ok = Transaction(
        account_id=acc_b.id,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("220.00"),
        currency="TND",
        description="Merchant charge B",
        status=TransactionStatus.COMPLETED,
    )
    session.add_all([card_a, card_b, tx_a_ok, tx_a_pending, tx_b_ok])
    session.commit()
    return {
        "user_a": user_a,
        "user_b": user_b,
        "cust_a": cust_a,
        "cust_b": cust_b,
        "card_a": card_a,
        "card_b": card_b,
        "tx_a_ok": tx_a_ok,
        "tx_a_pending": tx_a_pending,
        "tx_b_ok": tx_b_ok,
    }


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


def test_cards_and_card_request_persistence_pg(db_session: Session) -> None:
    data = _seed_cards_and_transactions(db_session)
    client_a = _client_for(db_session, data["user_a"], data["cust_a"])
    client_b = _client_for(db_session, data["user_b"], data["cust_b"])

    # List & detail isolation
    assert client_a.get("/api/v1/cards").json()["total"] == 1
    assert client_a.get(f"/api/v1/cards/{data['card_a'].id}").status_code == 200
    assert client_a.get(f"/api/v1/cards/{data['card_b'].id}").status_code == 404
    assert client_b.get(f"/api/v1/cards/{data['card_a'].id}").status_code == 404

    # Submit BLOCK request -> persisted as PENDING_ADMIN_APPROVAL; card remains ACTIVE
    req_resp = client_a.post(
        f"/api/v1/cards/{data['card_a'].id}/requests",
        json={"request_type": "BLOCK", "reason": "Suspected loss"},
    )
    assert req_resp.status_code == 201
    req_id = uuid.UUID(req_resp.json()["id"])

    db_session.refresh(data["card_a"])
    persisted_req = db_session.scalar(select(CardRequest).where(CardRequest.id == req_id))
    assert data["card_a"].status == CardStatus.ACTIVE
    assert persisted_req.status == CardRequestStatus.PENDING_ADMIN_APPROVAL

    # Duplicate pending request blocked -> 409
    assert (
        client_a.post(
            f"/api/v1/cards/{data['card_a'].id}/requests",
            json={"request_type": "BLOCK", "reason": "Retry"},
        ).status_code
        == 409
    )

    # Audit event persisted
    audit_actions = db_session.scalars(
        select(AuditLog.action).where(AuditLog.entity_id == str(req_id))
    ).all()
    assert "CARD_REQUEST_CREATED" in audit_actions


def test_disputes_persistence_isolation_and_audit_pg(db_session: Session) -> None:
    data = _seed_cards_and_transactions(db_session)
    client_a = _client_for(db_session, data["user_a"], data["cust_a"])
    client_b = _client_for(db_session, data["user_b"], data["cust_b"])

    # Reject cross-customer tx (404) and pending tx (422)
    assert (
        client_a.post(
            "/api/v1/disputes",
            json={
                "transaction_id": str(data["tx_b_ok"].id),
                "reason": "Fraud",
                "description": "Not mine",
            },
        ).status_code
        == 404
    )
    assert (
        client_a.post(
            "/api/v1/disputes",
            json={
                "transaction_id": str(data["tx_a_pending"].id),
                "reason": "Pending issue",
                "description": "Cannot dispute pending",
            },
        ).status_code
        == 422
    )

    # Valid dispute persisted as PENDING_ADMIN_APPROVAL
    created = client_a.post(
        "/api/v1/disputes",
        json={
            "transaction_id": str(data["tx_a_ok"].id),
            "reason": "Unrecognized charge",
            "description": "Simulated customer dispute",
        },
    )
    assert created.status_code == 201
    dispute_id = uuid.UUID(created.json()["id"])

    persisted = db_session.scalar(select(Dispute).where(Dispute.id == dispute_id))
    assert persisted.status == DisputeStatus.PENDING_ADMIN_APPROVAL
    assert persisted.resolved_at is None

    # Duplicate active dispute -> 409
    assert (
        client_a.post(
            "/api/v1/disputes",
            json={
                "transaction_id": str(data["tx_a_ok"].id),
                "reason": "Dup",
                "description": "Duplicate dispute",
            },
        ).status_code
        == 409
    )

    # Cross-customer dispute isolation
    assert client_b.get(f"/api/v1/disputes/{dispute_id}").status_code == 404
    assert client_b.get("/api/v1/disputes").json()["total"] == 0

    # Audit event persisted
    audit_actions = db_session.scalars(
        select(AuditLog.action).where(AuditLog.entity_id == str(dispute_id))
    ).all()
    assert "DISPUTE_CREATED" in audit_actions
