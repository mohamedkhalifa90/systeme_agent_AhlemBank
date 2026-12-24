"""Phase 5.4 PostgreSQL integration tests — state-changing MCP tools.

Verifies real service behavior end-to-end: beneficiary CUD, transfer
prepare/cancel (no execution path), card requests staying
PENDING_ADMIN_APPROVAL, dispute eligibility/duplicates, audit events,
rollback, ownership isolation, and read-only guarantees.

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
from app.banking.cards.models import (
    Card,
    CardRequest,
    CardRequestStatus,
    CardStatus,
    CardType,
)
from app.banking.disputes.models import Dispute  # noqa: F401 — mappers via registry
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
from app.core.model_registry import REGISTERED_MODELS  # noqa: F401
from app.identity.models import Customer, Role, RoleName, User

from banking_mcp.context import AuthContext, reset_auth_context, set_auth_context
from banking_mcp.tools import _common
from banking_mcp.tools.beneficiaries import (
    create_beneficiary,
    delete_beneficiary,
    get_beneficiaries,
)
from banking_mcp.tools.cards import request_card_action
from banking_mcp.tools.disputes import create_dispute
from banking_mcp.tools.transfers import cancel_transfer, prepare_transfer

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
        email=f"mcp54-{tag}-{suffix}@example.test",
        password_hash="x",
        role_id=role.id,
    )
    session.add(user)
    session.flush()
    customer = Customer(
        user_id=user.id,
        pdi=f"PDI-54{tag}-{suffix}",
        first_name=f"Cust{tag}",
        last_name="Mcp54",
    )
    session.add(customer)
    session.flush()
    return user, customer


def _account(session, customer, tag, balance="1000.00") -> Account:
    suffix = uuid.uuid4().hex[:8]
    acc = Account(
        customer_id=customer.id,
        account_number=f"TN5454{tag}{suffix}01",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal(balance),
        status=AccountStatus.ACTIVE,
    )
    session.add(acc)
    session.flush()
    return acc


def _beneficiary(session, customer, name, acc_num) -> Beneficiary:
    ben = Beneficiary(
        customer_id=customer.id,
        name=name,
        bank_name="Ahlem Bank",
        account_number=acc_num,
        is_internal=False,
    )
    session.add(ben)
    session.flush()
    return ben


def _transfer(session, customer, acc, ben, status, key) -> Transfer:
    t = Transfer(
        customer_id=customer.id,
        source_account_id=acc.id,
        beneficiary_id=ben.id,
        amount=Decimal("50.00"),
        currency="TND",
        description="seeded",
        status=status,
        idempotency_key=key,
        beneficiary_snapshot_name=ben.name,
        beneficiary_snapshot_bank_name=ben.bank_name,
        beneficiary_snapshot_account_number=ben.account_number,
        beneficiary_snapshot_is_internal=False,
    )
    session.add(t)
    session.flush()
    return t


def _transaction(session, acc, status=TransactionStatus.COMPLETED) -> Transaction:
    tx = Transaction(
        account_id=acc.id,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("20.00"),
        currency="TND",
        description="seed tx",
        status=status,
        transaction_date=datetime.now(timezone.utc),
    )
    session.add(tx)
    session.flush()
    return tx


@pytest.fixture()
def seeded(db_session):
    user_a, cust_a = _seed_customer(db_session, "A")
    user_b, cust_b = _seed_customer(db_session, "B")
    suffix = uuid.uuid4().hex[:8]

    acc_a = _account(db_session, cust_a, "A")
    acc_b = _account(db_session, cust_b, "B", "250.00")

    ben_free = _beneficiary(db_session, cust_a, "Free Payee", f"TN-FREE-{suffix}")
    ben_used = _beneficiary(db_session, cust_a, "Used Payee", f"TN-USED-{suffix}")

    t_pending = _transfer(
        db_session, cust_a, acc_a, ben_used,
        TransferStatus.PENDING_CLIENT_CONFIRMATION, f"seed-{suffix}-p",
    )
    # second pending transfer to test double-cancel
    t_pending2 = _transfer(
        db_session, cust_a, acc_a, ben_used,
        TransferStatus.PENDING_CLIENT_CONFIRMATION, f"seed-{suffix}-p2",
    )
    # executed transfer for invalid-cancel test
    t_exec = Transfer(
        customer_id=cust_a.id,
        source_account_id=acc_a.id,
        beneficiary_id=ben_used.id,
        amount=Decimal("10.00"),
        currency="TND",
        status=TransferStatus.EXECUTED,
        idempotency_key=f"seed-{suffix}-e",
        confirmed_at=datetime.now(timezone.utc),
        executed_at=datetime.now(timezone.utc),
        beneficiary_snapshot_name=ben_used.name,
        beneficiary_snapshot_bank_name=ben_used.bank_name,
        beneficiary_snapshot_account_number=ben_used.account_number,
        beneficiary_snapshot_is_internal=False,
    )
    db_session.add(t_exec)

    tx_done = _transaction(db_session, acc_a, TransactionStatus.COMPLETED)
    tx_pending = _transaction(db_session, acc_a, TransactionStatus.PENDING)

    card_a = Card(
        account_id=acc_a.id,
        masked_number="**** **** **** 5555",
        card_type=CardType.DEBIT,
        expiration_month=3,
        expiration_year=2032,
        status=CardStatus.ACTIVE,
    )
    db_session.add(card_a)
    db_session.flush()
    db_session.commit()

    return {
        "user_a": user_a, "cust_a": cust_a, "acc_a": acc_a,
        "user_b": user_b, "cust_b": cust_b, "acc_b": acc_b,
        "ben_free": ben_free, "ben_used": ben_used,
        "t_pending": t_pending, "t_pending2": t_pending2, "t_exec": t_exec,
        "tx_done": tx_done, "tx_pending": tx_pending, "card_a": card_a,
    }


@pytest.fixture()
def as_a(seeded, db_session, monkeypatch):
    @contextmanager
    def fake_scope():
        yield db_session

    monkeypatch.setattr(_common, "session_scope", fake_scope)
    token = set_auth_context(AuthContext(
        user_id=seeded["user_a"].id, role="BANKING_CLIENT",
        pdi=seeded["cust_a"].pdi, customer_id=seeded["cust_a"].id,
    ))
    yield seeded
    reset_auth_context(token)


@pytest.fixture()
def as_b(seeded, db_session, monkeypatch):
    @contextmanager
    def fake_scope():
        yield db_session

    monkeypatch.setattr(_common, "session_scope", fake_scope)
    token = set_auth_context(AuthContext(
        user_id=seeded["user_b"].id, role="BANKING_CLIENT",
        pdi=seeded["cust_b"].pdi, customer_id=seeded["cust_b"].id,
    ))
    yield seeded
    reset_auth_context(token)


# ---------- Beneficiaries ----------


def test_create_beneficiary_success_and_audit(as_a, db_session):
    result = create_beneficiary(
        name="New Payee", bank_name="Other Bank",
        account_number="TN-NEW-001", is_internal=False,
    )
    assert result["name"] == "New Payee"
    assert result["is_internal"] is False
    audit = db_session.scalar(
        select(AuditLog).where(AuditLog.action == "BENEFICIARY_CREATED")
    )
    assert audit is not None
    assert str(audit.actor_user_id) == str(as_a["user_a"].id)


def test_create_beneficiary_duplicate_rejected(as_a):
    with pytest.raises(ToolError, match="already exists"):
        create_beneficiary(
            name="Dup", bank_name="Ahlem Bank",
            account_number=as_a["ben_free"].account_number,
        )


def test_create_beneficiary_invalid_internal_rejected(as_a):
    with pytest.raises(ToolError):
        create_beneficiary(
            name="Bad Internal", bank_name="Ahlem Bank",
            account_number="TN-NOPE", is_internal=True,
        )


def test_delete_beneficiary_success(as_a, db_session):
    ben_id = as_a["ben_free"].id
    result = delete_beneficiary(ben_id)
    assert result == {"deleted": True, "beneficiary_id": str(ben_id)}
    names = {b["name"] for b in get_beneficiaries()["items"]}
    assert "Free Payee" not in names


def test_delete_beneficiary_referenced_rejected(as_a):
    with pytest.raises(ToolError, match="referenced by existing transfers"):
        delete_beneficiary(as_a["ben_used"].id)


# ---------- Transfers ----------


def test_prepare_transfer_no_balance_movement(as_a, db_session):
    before = db_session.get(Account, as_a["acc_a"].id).balance
    tx_count_before = db_session.scalar(
        select(func.count()).select_from(Transaction)
    )
    result = prepare_transfer(
        source_account_id=as_a["acc_a"].id,
        beneficiary_id=as_a["ben_free"].id,
        amount=Decimal("75.50"),
        description="prepared via mcp",
    )
    assert result["status"] == "PENDING_CLIENT_CONFIRMATION"
    after = db_session.get(Account, as_a["acc_a"].id).balance
    assert after == before
    tx_count_after = db_session.scalar(
        select(func.count()).select_from(Transaction)
    )
    assert tx_count_after == tx_count_before


def test_prepare_transfer_idempotent_replay(as_a):
    key = f"idem-{uuid.uuid4().hex[:12]}"
    first = prepare_transfer(
        source_account_id=as_a["acc_a"].id,
        beneficiary_id=as_a["ben_free"].id,
        amount=Decimal("10.00"), idempotency_key=key,
    )
    second = prepare_transfer(
        source_account_id=as_a["acc_a"].id,
        beneficiary_id=as_a["ben_free"].id,
        amount=Decimal("10.00"), idempotency_key=key,
    )
    assert first["id"] == second["id"]


def test_cancel_transfer_success(as_a, db_session):
    result = cancel_transfer(as_a["t_pending"].id)
    assert result["status"] == "CANCELLED"
    audit = db_session.scalar(
        select(AuditLog).where(AuditLog.action == "TRANSFER_CANCELLED")
    )
    assert audit is not None


def test_cancel_transfer_invalid_state(as_a):
    with pytest.raises(ToolError):
        cancel_transfer(as_a["t_exec"].id)  # EXECUTED cannot be cancelled
    # double-cancel also rejected
    cancel_transfer(as_a["t_pending2"].id)
    with pytest.raises(ToolError):
        cancel_transfer(as_a["t_pending2"].id)


def test_cancel_transfer_cross_customer(as_b):
    with pytest.raises(ToolError):
        cancel_transfer(as_b["t_pending"].id)


# ---------- Cards ----------


def test_request_card_action_block_pending_only(as_a, db_session):
    result = request_card_action(
        card_id=as_a["card_a"].id, request_type="BLOCK", reason="lost",
    )
    assert result["status"] == "PENDING_ADMIN_APPROVAL"
    assert result["request_type"] == "BLOCK"
    # card status NOT modified
    card = db_session.get(Card, as_a["card_a"].id)
    assert card.status == CardStatus.ACTIVE
    req = db_session.scalar(select(CardRequest))
    assert req.status == CardRequestStatus.PENDING_ADMIN_APPROVAL


def test_request_card_action_duplicate_rejected(as_a):
    request_card_action(
        card_id=as_a["card_a"].id, request_type="BLOCK", reason="lost",
    )
    with pytest.raises(ToolError, match="pending card request"):
        request_card_action(
            card_id=as_a["card_a"].id, request_type="UNBLOCK", reason="again",
        )


def test_request_card_action_unblock_already_active(as_a):
    with pytest.raises(ToolError, match="already active"):
        request_card_action(
            card_id=as_a["card_a"].id, request_type="UNBLOCK", reason="why",
        )


# ---------- Disputes ----------


def test_create_dispute_success(as_a, db_session):
    result = create_dispute(
        transaction_id=as_a["tx_done"].id,
        reason="fraud", description="I did not make this purchase",
    )
    assert result["status"] == "PENDING_ADMIN_APPROVAL"
    audit = db_session.scalar(
        select(AuditLog).where(AuditLog.action == "DISPUTE_CREATED")
    )
    assert audit is not None


def test_create_dispute_pending_tx_rejected(as_a):
    with pytest.raises(ToolError, match="completed transactions"):
        create_dispute(
            transaction_id=as_a["tx_pending"].id,
            reason="x", description="y",
        )


def test_create_dispute_duplicate_rejected(as_a):
    create_dispute(
        transaction_id=as_a["tx_done"].id, reason="a", description="b",
    )
    with pytest.raises(ToolError, match="active dispute"):
        create_dispute(
            transaction_id=as_a["tx_done"].id, reason="c", description="d",
        )


# ---------- Cross-customer isolation (single-context tests) ----------


def test_cross_customer_writes_rejected(as_b):
    """Customer B cannot mutate any of customer A's resources."""
    with pytest.raises(ToolError):
        cancel_transfer(as_b["t_pending"].id)
    with pytest.raises(ToolError):
        delete_beneficiary(as_b["ben_free"].id)
    with pytest.raises(ToolError):
        request_card_action(
            card_id=as_b["card_a"].id, request_type="BLOCK", reason="x",
        )
    with pytest.raises(ToolError):
        create_dispute(
            transaction_id=as_b["tx_done"].id, reason="x", description="y",
        )
    with pytest.raises(ToolError):
        prepare_transfer(
            source_account_id=as_b["acc_a"].id,  # A's account
            beneficiary_id=as_b["ben_free"].id,
            amount=Decimal("1.00"),
        )


def test_admin_context_denied_write(as_a, db_session, monkeypatch):
    @contextmanager
    def fake_scope():
        yield db_session

    monkeypatch.setattr(_common, "session_scope", fake_scope)
    token = set_auth_context(
        AuthContext(user_id=uuid.uuid4(), role="BANKING_ADMIN")
    )
    try:
        with pytest.raises(ToolError, match="retail customers"):
            create_beneficiary(name="x", bank_name="y", account_number="z")
        with pytest.raises(ToolError, match="retail customers"):
            cancel_transfer(as_a["t_pending"].id)
    finally:
        reset_auth_context(token)
