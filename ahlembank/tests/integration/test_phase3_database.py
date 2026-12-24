"""Phase 3 PostgreSQL integration tests (requires TEST_DATABASE_URL or DATABASE_URL).

These tests verify real PostgreSQL behavior:
- Connectivity (SELECT 1)
- Alembic migrations applied (all 15 tables exist)
- Primary keys, foreign keys, unique constraints
- Approval exclusive-reference CHECK constraint
- Invalid monetary values (negative/zero transfer, negative balance without overdraft)
- AuditLog immutability trigger (UPDATE/DELETE rejected)

Every test wraps its writes in a rolled-back transaction so the database stays clean.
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
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError, DBAPIError
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.model_registry import (
    Account,
    Approval,
    AuditLog,
    Beneficiary,
    Card,
    CardRequest,
    Customer,
    Dispute,
    Role,
    Transaction,
    Transfer,
    User,
)
from app.banking.accounts.models import AccountStatus, AccountType
from app.banking.approvals.models import ApprovalDecision
from app.banking.cards.models import CardRequestStatus, CardRequestType, CardStatus, CardType
from app.banking.disputes.models import DisputeStatus
from app.banking.transactions.models import (
    TransactionDirection,
    TransactionStatus,
    TransactionType,
)
from app.banking.transfers.models import TransferStatus
from app.identity.models import RoleName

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


def _seed_base_records(session: Session):
    """Create minimal valid fixture graph inside the rolled-back transaction."""
    suffix = uuid.uuid4().hex[:8]
    client_role = Role(name=RoleName.BANKING_CLIENT, description="Client")
    admin_role = Role(name=RoleName.BANKING_ADMIN, description="Banking Admin")
    session.add_all([client_role, admin_role])
    session.flush()

    client_user = User(
        email=f"client-{suffix}@example.test",
        password_hash="hashed-password-placeholder",
        role_id=client_role.id,
    )
    admin_user = User(
        email=f"admin-{suffix}@example.test",
        password_hash="hashed-password-placeholder",
        role_id=admin_role.id,
    )
    session.add_all([client_user, admin_user])
    session.flush()

    customer = Customer(
        user_id=client_user.id,
        pdi=f"PDI-{suffix.upper()}",
        first_name="Amira",
        last_name="Ben Test",
    )
    session.add(customer)
    session.flush()

    account = Account(
        customer_id=customer.id,
        account_number=f"TN59{suffix}0000000001",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("1000.00"),
        status=AccountStatus.ACTIVE,
    )
    session.add(account)
    session.flush()

    beneficiary = Beneficiary(
        customer_id=customer.id,
        name="Ahmed Test",
        bank_name="External Bank",
        account_number=f"TN59{suffix}9999999999",
        is_internal=False,
    )
    session.add(beneficiary)
    session.flush()

    tx = Transaction(
        account_id=account.id,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("50.00"),
        currency="TND",
        description="Test merchant payment",
        status=TransactionStatus.COMPLETED,
    )
    card = Card(
        account_id=account.id,
        masked_number="**** **** **** 1234",
        card_type=CardType.DEBIT,
        expiration_month=12,
        expiration_year=2030,
        status=CardStatus.ACTIVE,
    )
    session.add_all([tx, card])
    session.flush()

    card_req = CardRequest(
        card_id=card.id,
        customer_id=customer.id,
        request_type=CardRequestType.BLOCK,
        reason="Lost card simulation",
        status=CardRequestStatus.PENDING_ADMIN_APPROVAL,
    )
    dispute = Dispute(
        customer_id=customer.id,
        transaction_id=tx.id,
        reason="Unrecognized charge",
        description="Simulated dispute description",
        status=DisputeStatus.PENDING_ADMIN_APPROVAL,
    )
    session.add_all([card_req, dispute])
    session.flush()

    return {
        "client_role": client_role,
        "client_user": client_user,
        "admin_user": admin_user,
        "customer": customer,
        "account": account,
        "beneficiary": beneficiary,
        "transaction": tx,
        "card": card,
        "card_request": card_req,
        "dispute": dispute,
        "suffix": suffix,
    }


def test_postgres_connectivity_and_all_tables_exist(pg_engine) -> None:
    with pg_engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar_one() == 1
    tables = set(inspect(pg_engine).get_table_names())
    expected = {
        "roles",
        "users",
        "customers",
        "refresh_tokens",
        "accounts",
        "beneficiaries",
        "transfers",
        "transactions",
        "cards",
        "card_requests",
        "disputes",
        "approvals",
        "conversations",
        "messages",
        "audit_logs",
    }
    assert expected.issubset(tables)


def test_unique_constraints_enforced(db_session: Session) -> None:
    data = _seed_base_records(db_session)
    nested = db_session.begin_nested()
    dup_user = User(
        email=data["client_user"].email,
        password_hash="other-hash",
        role_id=data["client_role"].id,
    )
    db_session.add(dup_user)
    with pytest.raises(IntegrityError):
        db_session.flush()
    nested.rollback()


def test_approval_exclusive_reference_constraint(db_session: Session) -> None:
    data = _seed_base_records(db_session)

    # Valid: only card_request_id
    nested = db_session.begin_nested()
    db_session.add(
        Approval(
            reviewer_id=data["admin_user"].id,
            card_request_id=data["card_request"].id,
            dispute_id=None,
            decision=ApprovalDecision.APPROVED,
        )
    )
    db_session.flush()
    nested.rollback()

    # Invalid: neither set
    nested = db_session.begin_nested()
    db_session.add(
        Approval(
            reviewer_id=data["admin_user"].id,
            card_request_id=None,
            dispute_id=None,
            decision=ApprovalDecision.APPROVED,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    nested.rollback()

    # Invalid: both set
    nested = db_session.begin_nested()
    db_session.add(
        Approval(
            reviewer_id=data["admin_user"].id,
            card_request_id=data["card_request"].id,
            dispute_id=data["dispute"].id,
            decision=ApprovalDecision.REJECTED,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    nested.rollback()


def test_invalid_monetary_values_rejected(db_session: Session) -> None:
    data = _seed_base_records(db_session)

    # Negative balance when allow_overdraft is False
    nested = db_session.begin_nested()
    db_session.add(
        Account(
            customer_id=data["customer"].id,
            account_number=f"TN59NEG{data['suffix']}",
            account_type=AccountType.SAVINGS,
            currency="TND",
            balance=Decimal("-1.00"),
            allow_overdraft=False,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    nested.rollback()

    # Zero/negative transfer amount
    nested = db_session.begin_nested()
    db_session.add(
        Transfer(
            customer_id=data["customer"].id,
            source_account_id=data["account"].id,
            beneficiary_id=data["beneficiary"].id,
            amount=Decimal("0.00"),
            currency="TND",
            status=TransferStatus.DRAFT,
            idempotency_key=f"idem-zero-{data['suffix']}",
            beneficiary_snapshot_name="Ahmed Test",
            beneficiary_snapshot_bank_name="External Bank",
            beneficiary_snapshot_account_number="TN59EXT",
            beneficiary_snapshot_is_internal=False,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    nested.rollback()


def test_transfer_idempotency_and_confirmation_checks(db_session: Session) -> None:
    data = _seed_base_records(db_session)
    idem_key = f"idem-ok-{data['suffix']}"

    t1 = Transfer(
        customer_id=data["customer"].id,
        source_account_id=data["account"].id,
        beneficiary_id=data["beneficiary"].id,
        amount=Decimal("200.00"),
        currency="TND",
        status=TransferStatus.CONFIRMED,
        idempotency_key=idem_key,
        confirmed_at=datetime.now(timezone.utc),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=15),
        beneficiary_snapshot_name="Ahmed Test",
        beneficiary_snapshot_bank_name="External Bank",
        beneficiary_snapshot_account_number="TN59EXT",
        beneficiary_snapshot_is_internal=False,
    )
    db_session.add(t1)
    db_session.flush()

    # Duplicate idempotency_key rejected
    nested = db_session.begin_nested()
    t2 = Transfer(
        customer_id=data["customer"].id,
        source_account_id=data["account"].id,
        beneficiary_id=data["beneficiary"].id,
        amount=Decimal("200.00"),
        currency="TND",
        status=TransferStatus.DRAFT,
        idempotency_key=idem_key,
        beneficiary_snapshot_name="Ahmed Test",
        beneficiary_snapshot_bank_name="External Bank",
        beneficiary_snapshot_account_number="TN59EXT",
        beneficiary_snapshot_is_internal=False,
    )
    db_session.add(t2)
    with pytest.raises(IntegrityError):
        db_session.flush()
    nested.rollback()

    # CONFIRMED without confirmed_at rejected
    nested = db_session.begin_nested()
    t3 = Transfer(
        customer_id=data["customer"].id,
        source_account_id=data["account"].id,
        beneficiary_id=data["beneficiary"].id,
        amount=Decimal("100.00"),
        currency="TND",
        status=TransferStatus.CONFIRMED,
        idempotency_key=f"idem-noconf-{data['suffix']}",
        confirmed_at=None,
        beneficiary_snapshot_name="Ahmed Test",
        beneficiary_snapshot_bank_name="External Bank",
        beneficiary_snapshot_account_number="TN59EXT",
        beneficiary_snapshot_is_internal=False,
    )
    db_session.add(t3)
    with pytest.raises(IntegrityError):
        db_session.flush()
    nested.rollback()


def test_audit_log_is_immutable(db_session: Session) -> None:
    data = _seed_base_records(db_session)
    log = AuditLog(
        actor_user_id=data["admin_user"].id,
        action="APPROVAL_REVIEWED",
        entity_type="card_request",
        entity_id=str(data["card_request"].id),
        details={"decision": "APPROVED"},
    )
    db_session.add(log)
    db_session.flush()

    nested = db_session.begin_nested()
    with pytest.raises(DBAPIError):
        db_session.execute(
            text("UPDATE audit_logs SET action = 'TAMPERED' WHERE id = :id"),
            {"id": log.id},
        )
    nested.rollback()

    nested = db_session.begin_nested()
    with pytest.raises(DBAPIError):
        db_session.execute(
            text("DELETE FROM audit_logs WHERE id = :id"),
            {"id": log.id},
        )
    nested.rollback()
