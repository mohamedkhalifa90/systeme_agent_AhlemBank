"""Phase 5.3 PostgreSQL integration tests — read-only MCP banking tools.

Invokes the registered tool functions in-process with a fabricated
AuthContext (identity is a ContextVar; the JWT middleware is covered by
test_auth_db.py). Only session_scope is redirected to the test transaction.

Skipped cleanly when TEST_DATABASE_URL / DATABASE_URL is not configured.
"""

from __future__ import annotations

import os
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

MCP_SERVER_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = MCP_SERVER_DIR.parent / "backend"
for p in (str(MCP_SERVER_DIR), str(BACKEND_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from app.banking.accounts.models import Account, AccountStatus, AccountType
from app.banking.audit.models import AuditLog
from app.banking.cards.models import Card, CardStatus, CardType
from app.banking.disputes.models import Dispute, DisputeStatus
from app.banking.transactions.models import (
    Transaction,
    TransactionDirection,
    TransactionStatus,
    TransactionType,
)
from app.banking.transfers.models import (
    Beneficiary,
    Transfer,
    TransferStatus,
)
from app.core.model_registry import REGISTERED_MODELS  # noqa: F401 — register all mappers
from app.identity.models import Customer, Role, RoleName, User

from banking_mcp.context import AuthContext, reset_auth_context, set_auth_context
from banking_mcp.tools import _common
from banking_mcp.tools.accounts import (
    get_account_balance,
    get_account_details,
    get_accounts,
)
from banking_mcp.tools.beneficiaries import (
    get_beneficiary_details,
    get_beneficiaries,
)
from banking_mcp.tools.cards import get_card_details, get_cards
from banking_mcp.tools.disputes import get_dispute_details, get_disputes
from banking_mcp.tools.transactions import (
    get_transaction_details,
    get_transactions,
)
from banking_mcp.tools.transfers import get_transfer_details, get_transfers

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
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer_tx.rollback()
    connection.close()


def _get_or_create_role(session: Session) -> Role:
    role = session.scalar(select(Role).where(Role.name == RoleName.BANKING_CLIENT))
    if role is None:
        role = Role(name=RoleName.BANKING_CLIENT, description="Retail client")
        session.add(role)
        session.flush()
    return role


def _seed_customer(session: Session, tag: str) -> tuple[User, Customer]:
    suffix = uuid.uuid4().hex[:8]
    role = _get_or_create_role(session)
    user = User(
        email=f"mcp53-{tag}-{suffix}@example.test",
        password_hash="x",
        role_id=role.id,
    )
    session.add(user)
    session.flush()
    customer = Customer(
        user_id=user.id,
        pdi=f"PDI-53{tag}-{suffix}",
        first_name=f"Cust{tag}",
        last_name="Mcp53",
    )
    session.add(customer)
    session.flush()
    return user, customer


@pytest.fixture()
def seeded(db_session):
    """Customer A with a full banking graph; customer B with one account only."""
    user_a, cust_a = _seed_customer(db_session, "A")
    user_b, cust_b = _seed_customer(db_session, "B")
    suffix = uuid.uuid4().hex[:8]

    acc_a = Account(
        customer_id=cust_a.id,
        account_number=f"TN5353A{suffix}01",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("1000.00"),
        status=AccountStatus.ACTIVE,
    )
    acc_b = Account(
        customer_id=cust_b.id,
        account_number=f"TN5353B{suffix}01",
        account_type=AccountType.SAVINGS,
        currency="TND",
        balance=Decimal("250.00"),
        status=AccountStatus.ACTIVE,
    )
    db_session.add_all([acc_a, acc_b])
    db_session.flush()

    tx_a = Transaction(
        account_id=acc_a.id,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("75.00"),
        currency="TND",
        description="Merchant charge A",
        status=TransactionStatus.COMPLETED,
        transaction_date=datetime.now(timezone.utc),
    )
    db_session.add(tx_a)
    db_session.flush()

    ben_a = Beneficiary(
        customer_id=cust_a.id,
        name="Payee A",
        bank_name="Ahlem Bank",
        account_number=f"TN-BEN-{suffix}",
        is_internal=False,
    )
    db_session.add(ben_a)
    db_session.flush()

    transfer_a = Transfer(
        customer_id=cust_a.id,
        source_account_id=acc_a.id,
        beneficiary_id=ben_a.id,
        amount=Decimal("100.00"),
        currency="TND",
        description="Test transfer",
        status=TransferStatus.PENDING_CLIENT_CONFIRMATION,
        idempotency_key=f"mcp53-{suffix}",
        beneficiary_snapshot_name=ben_a.name,
        beneficiary_snapshot_bank_name=ben_a.bank_name,
        beneficiary_snapshot_account_number=ben_a.account_number,
        beneficiary_snapshot_is_internal=False,
    )
    card_a = Card(
        account_id=acc_a.id,
        masked_number="**** **** **** 4321",
        card_type=CardType.DEBIT,
        expiration_month=11,
        expiration_year=2031,
        status=CardStatus.ACTIVE,
    )
    dispute_a = Dispute(
        customer_id=cust_a.id,
        transaction_id=tx_a.id,
        reason="Unauthorized charge",
        description="Customer disputes this transaction",
        status=DisputeStatus.REGISTERED,
    )
    db_session.add_all([transfer_a, card_a, dispute_a])
    db_session.flush()
    return {
        "user_a": user_a, "cust_a": cust_a, "acc_a": acc_a,
        "user_b": user_b, "cust_b": cust_b, "acc_b": acc_b,
        "tx_a": tx_a, "ben_a": ben_a, "transfer_a": transfer_a,
        "card_a": card_a, "dispute_a": dispute_a,
    }


@pytest.fixture()
def as_customer_a(seeded, db_session, monkeypatch):
    """Run tools as customer A against the test-transaction session."""
    @contextmanager
    def fake_scope():
        yield db_session

    monkeypatch.setattr(_common, "session_scope", fake_scope)
    ctx = AuthContext(
        user_id=seeded["user_a"].id,
        role="BANKING_CLIENT",
        pdi=seeded["cust_a"].pdi,
        customer_id=seeded["cust_a"].id,
    )
    token = set_auth_context(ctx)
    yield seeded
    reset_auth_context(token)


@pytest.fixture()
def as_customer_b(seeded, db_session, monkeypatch):
    @contextmanager
    def fake_scope():
        yield db_session

    monkeypatch.setattr(_common, "session_scope", fake_scope)
    ctx = AuthContext(
        user_id=seeded["user_b"].id,
        role="BANKING_CLIENT",
        pdi=seeded["cust_b"].pdi,
        customer_id=seeded["cust_b"].id,
    )
    token = set_auth_context(ctx)
    yield seeded
    reset_auth_context(token)


# ---------- Accounts ----------


def test_get_accounts_returns_only_own(as_customer_a):
    result = get_accounts()
    ids = {i["id"] for i in result["items"]}
    assert str(as_customer_a["acc_a"].id) in ids
    assert str(as_customer_a["acc_b"].id) not in ids
    assert result["total"] == 1


def test_get_account_details_and_balance(as_customer_a):
    acc = as_customer_a["acc_a"]
    details = get_account_details(acc.id)
    assert details["id"] == str(acc.id)
    assert details["account_number"] == acc.account_number
    balance = get_account_balance(acc.id)
    assert balance["balance"] == "1000.00"
    assert balance["currency"] == "TND"


def test_get_account_cross_customer_rejected(as_customer_b):
    with pytest.raises(ToolError):
        get_account_details(as_customer_b["acc_a"].id)
    with pytest.raises(ToolError):
        get_account_balance(as_customer_b["acc_a"].id)


# ---------- Transactions ----------


def test_get_transactions_and_details(as_customer_a):
    result = get_transactions()
    assert result["total"] == 1
    assert result["items"][0]["id"] == str(as_customer_a["tx_a"].id)
    detail = get_transaction_details(as_customer_a["tx_a"].id)
    assert detail["description"] == "Merchant charge A"


def test_get_transactions_filters_and_pagination(as_customer_a):
    result = get_transactions(
        transaction_type="CARD_PAYMENT", page=1, page_size=10
    )
    assert result["total"] == 1
    empty = get_transactions(transaction_type="DEPOSIT")
    assert empty["total"] == 0 and empty["items"] == []
    with pytest.raises(ToolError):
        get_transactions(page=0)


def test_get_transaction_cross_customer_rejected(as_customer_b):
    with pytest.raises(ToolError):
        get_transaction_details(as_customer_b["tx_a"].id)


def test_customer_b_empty_transactions(as_customer_b):
    result = get_transactions()
    assert result["total"] == 0


# ---------- Beneficiaries ----------


def test_get_beneficiaries_and_details(as_customer_a):
    result = get_beneficiaries()
    assert result["total"] == 1
    assert result["items"][0]["name"] == "Payee A"
    detail = get_beneficiary_details(as_customer_a["ben_a"].id)
    assert detail["bank_name"] == "Ahlem Bank"


def test_get_beneficiary_cross_customer_rejected(as_customer_b):
    with pytest.raises(ToolError):
        get_beneficiary_details(as_customer_b["ben_a"].id)


# ---------- Transfers ----------


def test_get_transfers_and_details(as_customer_a):
    result = get_transfers()
    assert result["total"] == 1
    assert result["items"][0]["status"] == "PENDING_CLIENT_CONFIRMATION"
    detail = get_transfer_details(as_customer_a["transfer_a"].id)
    assert detail["amount"] == "100.00"
    assert detail["beneficiary_snapshot_name"] == "Payee A"


def test_get_transfers_status_filter(as_customer_a):
    result = get_transfers(status="EXECUTED")
    assert result["total"] == 0


def test_get_transfer_cross_customer_rejected(as_customer_b):
    with pytest.raises(ToolError):
        get_transfer_details(as_customer_b["transfer_a"].id)


# ---------- Cards ----------


def test_get_cards_masked_only(as_customer_a):
    result = get_cards()
    assert result["total"] == 1
    card = result["items"][0]
    assert card["masked_number"] == "**** **** **** 4321"
    assert "card_number" not in card and "pan" not in card
    detail = get_card_details(as_customer_a["card_a"].id)
    assert detail["masked_number"] == "**** **** **** 4321"


def test_get_card_cross_customer_rejected(as_customer_b):
    with pytest.raises(ToolError):
        get_card_details(as_customer_b["card_a"].id)


# ---------- Disputes ----------


def test_get_disputes_and_details(as_customer_a):
    result = get_disputes()
    assert result["total"] == 1
    assert result["items"][0]["status"] == "REGISTERED"
    detail = get_dispute_details(as_customer_a["dispute_a"].id)
    assert detail["reason"] == "Unauthorized charge"


def test_get_dispute_cross_customer_rejected(as_customer_b):
    with pytest.raises(ToolError):
        get_dispute_details(as_customer_b["dispute_a"].id)


# ---------- Read-only guarantee ----------


def test_tools_do_not_mutate_database(as_customer_a, db_session):
    audit_before = db_session.scalar(select(func.count()).select_from(AuditLog))
    balance_before = db_session.get(Account, as_customer_a["acc_a"].id).balance

    get_accounts()
    get_transactions()
    get_transfers()
    get_cards()
    get_disputes()
    get_beneficiaries()

    audit_after = db_session.scalar(select(func.count()).select_from(AuditLog))
    balance_after = db_session.get(Account, as_customer_a["acc_a"].id).balance
    assert audit_before == audit_after
    assert balance_before == balance_after
