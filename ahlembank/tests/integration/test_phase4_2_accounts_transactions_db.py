"""Phase 4.2 PostgreSQL integration tests — Accounts & Transactions read-only APIs.

Runs real SQLAlchemy 2.0 queries through the FastAPI endpoints against PostgreSQL.
All fixture records are created inside a transaction that is ALWAYS rolled back.
Skipped cleanly when TEST_DATABASE_URL / DATABASE_URL is not configured.
"""

from __future__ import annotations

import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.dependencies import CurrentUserContext, get_current_user, get_db
from app.banking.accounts.models import Account, AccountStatus, AccountType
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
    transaction = connection.begin()
    session = Session(bind=connection)
    try:
        yield session
    finally:
        session.close()
        if transaction.is_active:
            transaction.rollback()
        connection.close()


def _seed_two_customers(session: Session):
    suffix = uuid.uuid4().hex[:8]
    now = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)

    role = session.query(Role).filter(Role.name == RoleName.BANKING_CLIENT).first()
    if role is None:
        role = Role(name=RoleName.BANKING_CLIENT, description="Retail client")
        session.add(role)
        session.flush()

    user_a = User(
        email=f"cust-a-{suffix}@example.test",
        password_hash="hashed-placeholder",
        role_id=role.id,
    )
    user_b = User(
        email=f"cust-b-{suffix}@example.test",
        password_hash="hashed-placeholder",
        role_id=role.id,
    )
    session.add_all([user_a, user_b])
    session.flush()

    cust_a = Customer(
        user_id=user_a.id,
        pdi=f"PDI-A-{suffix.upper()}",
        first_name="Amira",
        last_name="ClientA",
    )
    cust_b = Customer(
        user_id=user_b.id,
        pdi=f"PDI-B-{suffix.upper()}",
        first_name="Bilel",
        last_name="ClientB",
    )
    session.add_all([cust_a, cust_b])
    session.flush()

    acc_a1 = Account(
        customer_id=cust_a.id,
        account_number=f"TN59A1{suffix}0001",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("1500.25"),
        status=AccountStatus.ACTIVE,
    )
    acc_a2 = Account(
        customer_id=cust_a.id,
        account_number=f"TN59A2{suffix}0002",
        account_type=AccountType.SAVINGS,
        currency="EUR",
        balance=Decimal("320.50"),
        status=AccountStatus.ACTIVE,
    )
    acc_b1 = Account(
        customer_id=cust_b.id,
        account_number=f"TN59B1{suffix}0001",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("8888.00"),
        status=AccountStatus.ACTIVE,
    )
    session.add_all([acc_a1, acc_a2, acc_b1])
    session.flush()

    tx_a1 = Transaction(
        account_id=acc_a1.id,
        transaction_type=TransactionType.DEPOSIT,
        direction=TransactionDirection.CREDIT,
        amount=Decimal("2000.00"),
        currency="TND",
        description="Salary credit",
        transaction_date=now - timedelta(days=5),
        status=TransactionStatus.COMPLETED,
    )
    tx_a2 = Transaction(
        account_id=acc_a1.id,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("49.75"),
        currency="TND",
        description="Groceries",
        transaction_date=now - timedelta(days=2),
        status=TransactionStatus.PENDING,
    )
    tx_a3 = Transaction(
        account_id=acc_a2.id,
        transaction_type=TransactionType.FEE,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("5.00"),
        currency="EUR",
        description="Monthly fee",
        transaction_date=now - timedelta(days=1),
        status=TransactionStatus.COMPLETED,
    )
    tx_b1 = Transaction(
        account_id=acc_b1.id,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("999.00"),
        currency="TND",
        description="Private transaction B",
        transaction_date=now,
        status=TransactionStatus.COMPLETED,
    )
    session.add_all([tx_a1, tx_a2, tx_a3, tx_b1])
    session.flush()

    return {
        "now": now,
        "user_a": user_a,
        "cust_a": cust_a,
        "acc_a1": acc_a1,
        "acc_a2": acc_a2,
        "acc_b1": acc_b1,
        "tx_a1": tx_a1,
        "tx_a2": tx_a2,
        "tx_a3": tx_a3,
        "tx_b1": tx_b1,
    }


def _client_for_customer(db_session: Session, user: User, customer: Customer) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: CurrentUserContext(
        user_id=user.id,
        role=RoleName.BANKING_CLIENT.value,
        pdi=customer.pdi,
        customer_id=customer.id,
    )
    return TestClient(app)


def test_accounts_integration_and_isolation(db_session: Session) -> None:
    data = _seed_two_customers(db_session)
    client = _client_for_customer(db_session, data["user_a"], data["cust_a"])

    listed = client.get("/api/v1/accounts")
    assert listed.status_code == 200
    assert listed.json()["total"] == 2
    assert {a["id"] for a in listed.json()["items"]} == {
        str(data["acc_a1"].id),
        str(data["acc_a2"].id),
    }

    detail = client.get(f"/api/v1/accounts/{data['acc_a1'].id}")
    assert detail.status_code == 200
    assert detail.json()["balance"] == "1500.25"
    assert detail.json()["currency"] == "TND"

    balance = client.get(f"/api/v1/accounts/{data['acc_a2'].id}/balance")
    assert balance.status_code == 200
    assert balance.json()["balance"] == "320.50"
    assert balance.json()["currency"] == "EUR"

    # Cross-customer isolation & nonexistent account -> 404
    assert client.get(f"/api/v1/accounts/{data['acc_b1'].id}").status_code == 404
    assert client.get(f"/api/v1/accounts/{data['acc_b1'].id}/balance").status_code == 404
    assert client.get(f"/api/v1/accounts/{uuid.uuid4()}").status_code == 404


def test_transactions_integration_filters_pagination_and_isolation(db_session: Session) -> None:
    data = _seed_two_customers(db_session)
    client = _client_for_customer(db_session, data["user_a"], data["cust_a"])

    listed = client.get("/api/v1/transactions")
    assert listed.status_code == 200
    assert listed.json()["total"] == 3
    assert [t["id"] for t in listed.json()["items"]] == [
        str(data["tx_a3"].id),
        str(data["tx_a2"].id),
        str(data["tx_a1"].id),
    ]

    # Filter by account, type, status, and date range
    assert (
        client.get(f"/api/v1/transactions?account_id={data['acc_a1'].id}").json()["total"] == 2
    )
    assert (
        client.get(f"/api/v1/transactions?account_id={data['acc_b1'].id}").json()["total"] == 0
    )
    assert (
        client.get("/api/v1/transactions?transaction_type=CARD_PAYMENT").json()["total"] == 1
    )
    assert (
        client.get("/api/v1/transactions?transaction_status=PENDING").json()["total"] == 1
    )

    start = (data["now"] - timedelta(days=3)).isoformat()
    end = (data["now"] - timedelta(days=1)).isoformat()
    by_date = client.get(
        "/api/v1/transactions",
        params={"start_date": start, "end_date": end},
    )
    assert by_date.status_code == 200
    assert [t["id"] for t in by_date.json()["items"]] == [
        str(data["tx_a3"].id),
        str(data["tx_a2"].id),
    ]

    # Pagination
    p1 = client.get("/api/v1/transactions?page=1&page_size=2").json()
    p2 = client.get("/api/v1/transactions?page=2&page_size=2").json()
    assert p1["total_pages"] == 2
    assert len(p1["items"]) == 2
    assert len(p2["items"]) == 1

    # Detail & cross-customer isolation
    det = client.get(f"/api/v1/transactions/{data['tx_a2'].id}")
    assert det.status_code == 200
    assert det.json()["amount"] == "49.75"
    assert client.get(f"/api/v1/transactions/{data['tx_b1'].id}").status_code == 404
    assert client.get(f"/api/v1/transactions/{uuid.uuid4()}").status_code == 404
