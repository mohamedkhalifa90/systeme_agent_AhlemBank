"""Phase 4.5 PostgreSQL integration tests — administrative approval workflows.

Uses join_transaction_mode="create_savepoint" for API tests so service commits
release savepoints and the outer transaction ALWAYS rolls back cleanly.

Skipped cleanly when TEST_DATABASE_URL / DATABASE_URL is not configured.
"""

from __future__ import annotations

import os
import sys
import threading
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.dependencies import CurrentUserContext, get_current_user, get_db
from app.banking.accounts.models import Account, AccountStatus, AccountType
from app.banking.approvals.models import Approval, ApprovalDecision
from app.banking.approvals.repository import ApprovalRepository
from app.banking.approvals.service import ApprovalService
from app.banking.audit.models import AuditLog
from app.banking.audit.repository import AuditRepository
from app.banking.cards.models import (
    Card,
    CardRequest,
    CardRequestStatus,
    CardRequestType,
    CardStatus,
    CardType,
)
from app.banking.disputes.models import Dispute, DisputeStatus
from app.banking.transactions.models import (
    Transaction,
    TransactionDirection,
    TransactionStatus,
    TransactionType,
)
from app.core.exceptions import ConflictError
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


def _get_or_create_role(session: Session, name: RoleName, description: str):
    role = session.scalar(select(Role).where(Role.name == name))
    if role is None:
        role = Role(name=name, description=description)
        session.add(role)
        session.flush()
    return role


def _seed_approval_data(session: Session):
    suffix = uuid.uuid4().hex[:8]
    client_role = _get_or_create_role(session, RoleName.BANKING_CLIENT, "Retail client")
    admin_role = _get_or_create_role(session, RoleName.BANKING_ADMIN, "Banking admin")
    system_role = _get_or_create_role(session, RoleName.SYSTEM_ADMIN, "System admin")

    client_user = User(
        email=f"p45-client-{suffix}@example.test",
        password_hash="hash-client",
        role_id=client_role.id,
    )
    admin_user = User(
        email=f"p45-admin-{suffix}@example.test",
        password_hash="hash-admin",
        role_id=admin_role.id,
    )
    system_user = User(
        email=f"p45-system-{suffix}@example.test",
        password_hash="hash-system",
        role_id=system_role.id,
    )
    session.add_all([client_user, admin_user, system_user])
    session.flush()

    customer = Customer(
        user_id=client_user.id,
        pdi=f"PDI-45-{suffix}",
        first_name="Approval",
        last_name="Customer",
    )
    session.add(customer)
    session.flush()

    account = Account(
        customer_id=customer.id,
        account_number=f"TN5945{suffix}01",
        account_type=AccountType.CHECKING,
        currency="TND",
        balance=Decimal("1000.00"),
        status=AccountStatus.ACTIVE,
    )
    session.add(account)
    session.flush()

    card_active = Card(
        account_id=account.id,
        masked_number="**** **** **** 1234",
        card_type=CardType.DEBIT,
        expiration_month=12,
        expiration_year=2030,
        status=CardStatus.ACTIVE,
    )
    card_blocked = Card(
        account_id=account.id,
        masked_number="**** **** **** 5678",
        card_type=CardType.PREPAID,
        expiration_month=6,
        expiration_year=2029,
        status=CardStatus.BLOCKED,
    )
    card_reject = Card(
        account_id=account.id,
        masked_number="**** **** **** 9999",
        card_type=CardType.CREDIT,
        expiration_month=3,
        expiration_year=2031,
        status=CardStatus.ACTIVE,
    )
    session.add_all([card_active, card_blocked, card_reject])
    session.flush()

    tx_ok = Transaction(
        account_id=account.id,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("80.00"),
        currency="TND",
        description="Merchant charge one",
        status=TransactionStatus.COMPLETED,
    )
    tx_reject = Transaction(
        account_id=account.id,
        transaction_type=TransactionType.CARD_PAYMENT,
        direction=TransactionDirection.DEBIT,
        amount=Decimal("45.00"),
        currency="TND",
        description="Merchant charge two",
        status=TransactionStatus.COMPLETED,
    )
    session.add_all([tx_ok, tx_reject])
    session.flush()

    block_request = CardRequest(
        card_id=card_active.id,
        customer_id=customer.id,
        request_type=CardRequestType.BLOCK,
        reason="Suspected loss",
        status=CardRequestStatus.PENDING_ADMIN_APPROVAL,
    )
    unblock_request = CardRequest(
        card_id=card_blocked.id,
        customer_id=customer.id,
        request_type=CardRequestType.UNBLOCK,
        reason="Card recovered",
        status=CardRequestStatus.PENDING_ADMIN_APPROVAL,
    )
    reject_request = CardRequest(
        card_id=card_reject.id,
        customer_id=customer.id,
        request_type=CardRequestType.BLOCK,
        reason="Unclear request",
        status=CardRequestStatus.PENDING_ADMIN_APPROVAL,
    )
    dispute_ok = Dispute(
        customer_id=customer.id,
        transaction_id=tx_ok.id,
        reason="Unrecognized charge",
        description="Customer disputes this charge.",
        status=DisputeStatus.PENDING_ADMIN_APPROVAL,
    )
    dispute_reject = Dispute(
        customer_id=customer.id,
        transaction_id=tx_reject.id,
        reason="Wrong amount",
        description="Customer reports an amount mismatch.",
        status=DisputeStatus.PENDING_ADMIN_APPROVAL,
    )
    session.add_all(
        [block_request, unblock_request, reject_request, dispute_ok, dispute_reject]
    )
    session.commit()
    return {
        "client_user": client_user,
        "admin_user": admin_user,
        "system_user": system_user,
        "customer": customer,
        "account": account,
        "card_active": card_active,
        "card_blocked": card_blocked,
        "card_reject": card_reject,
        "tx_ok": tx_ok,
        "tx_reject": tx_reject,
        "block_request": block_request,
        "unblock_request": unblock_request,
        "reject_request": reject_request,
        "dispute_ok": dispute_ok,
        "dispute_reject": dispute_reject,
        "suffix": suffix,
    }


def _client_for(
    db_session: Session,
    user: User,
    customer: Customer | None,
    role: RoleName,
    raise_server_exceptions: bool = True,
):
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: CurrentUserContext(
        user_id=user.id,
        role=role.value,
        pdi=customer.pdi if customer else None,
        customer_id=customer.id if customer else None,
    )
    return TestClient(app, raise_server_exceptions=raise_server_exceptions)


def _admin_client(db_session: Session, user: User) -> TestClient:
    return _client_for(db_session, user, None, RoleName.BANKING_ADMIN)


def test_approval_queue_listing_filters_and_detail_pg(db_session: Session) -> None:
    data = _seed_approval_data(db_session)
    admin = _admin_client(db_session, data["admin_user"])
    client = _client_for(db_session, data["client_user"], data["customer"], RoleName.BANKING_CLIENT)
    system = _client_for(db_session, data["system_user"], None, RoleName.SYSTEM_ADMIN)

    assert client.get("/api/v1/approvals").status_code == 403
    assert system.get("/api/v1/approvals").status_code == 403

    listed = admin.get("/api/v1/approvals")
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

    assert admin.get("/api/v1/approvals?status=PENDING").json()["total"] == 5
    assert admin.get("/api/v1/approvals?request_type=BLOCK").json()["total"] == 2
    assert admin.get("/api/v1/approvals?request_type=UNBLOCK").json()["total"] == 1
    assert admin.get("/api/v1/approvals?request_type=DISPUTE").json()["total"] == 2
    paged = admin.get("/api/v1/approvals?page=2&page_size=2")
    assert paged.status_code == 200
    assert paged.json()["total"] == 5
    assert paged.json()["total_pages"] == 3
    assert len(paged.json()["items"]) == 2

    detail = admin.get(f"/api/v1/approvals/{data['block_request'].id}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["request_type"] == "BLOCK"
    assert detail_body["card_request"]["card_id"] == str(data["card_active"].id)
    assert detail_body["card_request"]["card_status"] == "ACTIVE"
    assert detail_body["decisions"] == []

    dispute_detail = admin.get(f"/api/v1/approvals/{data['dispute_ok'].id}")
    assert dispute_detail.status_code == 200
    assert dispute_detail.json()["dispute"]["transaction_id"] == str(data["tx_ok"].id)


def test_card_block_unblock_rejection_and_audit_pg(db_session: Session) -> None:
    data = _seed_approval_data(db_session)
    admin = _admin_client(db_session, data["admin_user"])

    approved = admin.post(f"/api/v1/approvals/{data['block_request'].id}/approve", json={})
    assert approved.status_code == 200
    assert approved.json()["decision"] == "APPROVED"
    assert approved.json()["card_request_id"] == str(data["block_request"].id)

    db_session.refresh(data["card_active"])
    db_session.refresh(data["block_request"])
    assert data["card_active"].status == CardStatus.BLOCKED
    assert data["block_request"].status == CardRequestStatus.EXECUTED
    assert data["block_request"].processed_at is not None

    approval = db_session.scalar(
        select(Approval).where(Approval.card_request_id == data["block_request"].id)
    )
    assert approval is not None
    assert approval.decision == ApprovalDecision.APPROVED
    assert approval.reviewer_id == data["admin_user"].id
    assert approval.decided_at is not None

    audit_actions = set(
        db_session.scalars(
            select(AuditLog.action).where(AuditLog.entity_id == str(approval.id))
        ).all()
    )
    assert "APPROVAL_APPROVED" in audit_actions
    card_audit = db_session.scalar(
        select(AuditLog).where(
            AuditLog.action == "CARD_BLOCKED",
            AuditLog.entity_id == str(data["card_active"].id),
        )
    )
    assert card_audit is not None
    assert card_audit.actor_user_id == data["admin_user"].id

    # Duplicate decision is rejected and creates no second Approval row.
    duplicate = admin.post(f"/api/v1/approvals/{data['block_request'].id}/approve", json={})
    assert duplicate.status_code == 409
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(Approval)
            .where(Approval.card_request_id == data["block_request"].id)
        )
        == 1
    )

    unblocked = admin.post(
        f"/api/v1/approvals/{data['unblock_request'].id}/approve", json={}
    )
    assert unblocked.status_code == 200
    db_session.refresh(data["card_blocked"])
    db_session.refresh(data["unblock_request"])
    assert data["card_blocked"].status == CardStatus.ACTIVE
    assert data["unblock_request"].status == CardRequestStatus.EXECUTED

    rejected = admin.post(
        f"/api/v1/approvals/{data['reject_request'].id}/reject",
        json={"comment": "Request needs more verification"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["decision"] == "REJECTED"
    db_session.refresh(data["card_reject"])
    db_session.refresh(data["reject_request"])
    assert data["card_reject"].status == CardStatus.ACTIVE
    assert data["reject_request"].status == CardRequestStatus.REJECTED
    assert data["reject_request"].processed_at is not None

    rejected_approval = db_session.scalar(
        select(Approval).where(Approval.card_request_id == data["reject_request"].id)
    )
    assert rejected_approval is not None
    assert rejected_approval.decision == ApprovalDecision.REJECTED
    assert rejected_approval.comment == "Request needs more verification"


def test_dispute_approval_and_rejection_do_not_mutate_accounts_pg(
    db_session: Session,
) -> None:
    data = _seed_approval_data(db_session)
    admin = _admin_client(db_session, data["admin_user"])
    tx_count_before = db_session.scalar(select(func.count()).select_from(Transaction))

    approved = admin.post(f"/api/v1/approvals/{data['dispute_ok'].id}/approve", json={})
    assert approved.status_code == 200
    db_session.refresh(data["dispute_ok"])
    db_session.refresh(data["account"])
    assert data["dispute_ok"].status == DisputeStatus.REGISTERED
    assert data["dispute_ok"].resolved_at is None
    assert data["account"].balance == Decimal("1000.00")
    assert db_session.scalar(select(func.count()).select_from(Transaction)) == tx_count_before

    approval = db_session.scalar(
        select(Approval).where(Approval.dispute_id == data["dispute_ok"].id)
    )
    assert approval is not None
    assert approval.decision == ApprovalDecision.APPROVED
    assert approval.reviewer_id == data["admin_user"].id

    dispute_audit = db_session.scalar(
        select(AuditLog).where(
            AuditLog.action == "DISPUTE_APPROVED",
            AuditLog.entity_id == str(data["dispute_ok"].id),
        )
    )
    assert dispute_audit is not None

    rejected = admin.post(
        f"/api/v1/approvals/{data['dispute_reject'].id}/reject",
        json={"comment": "Insufficient evidence"},
    )
    assert rejected.status_code == 200
    db_session.refresh(data["dispute_reject"])
    db_session.refresh(data["account"])
    assert data["dispute_reject"].status == DisputeStatus.REJECTED
    assert data["dispute_reject"].resolved_at is not None
    assert data["account"].balance == Decimal("1000.00")
    assert db_session.scalar(select(func.count()).select_from(Transaction)) == tx_count_before


def test_approval_decision_rolls_back_on_failure_pg(
    db_session: Session, monkeypatch
) -> None:
    data = _seed_approval_data(db_session)
    # ServerErrorMiddleware sends the 500 response then re-raises; keep the
    # exception inside the test client so the HTTP contract and rolled-back
    # database state can both be asserted.
    admin = _client_for(
        db_session,
        data["admin_user"],
        None,
        RoleName.BANKING_ADMIN,
        raise_server_exceptions=False,
    )

    original_record = AuditRepository.record

    def _fail_on_card_event(self, **kwargs):
        if kwargs.get("action") == "CARD_BLOCKED":
            raise RuntimeError("Simulated audit failure")
        return original_record(self, **kwargs)

    monkeypatch.setattr(AuditRepository, "record", _fail_on_card_event)
    response = admin.post(f"/api/v1/approvals/{data['block_request'].id}/approve", json={})
    assert response.status_code == 500

    db_session.refresh(data["card_active"])
    db_session.refresh(data["block_request"])
    assert data["card_active"].status == CardStatus.ACTIVE
    assert data["block_request"].status == CardRequestStatus.PENDING_ADMIN_APPROVAL
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(Approval)
            .where(Approval.card_request_id == data["block_request"].id)
        )
        == 0
    )
    assert (
        db_session.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action == "APPROVAL_APPROVED")
        )
        == 0
    )


def _seed_committed_card_request(pg_engine):
    """Seed committed data for a true two-session concurrency check."""
    session = Session(bind=pg_engine)
    created_roles = []
    try:
        suffix = uuid.uuid4().hex[:8]
        roles = {}
        for name, desc in (
            (RoleName.BANKING_CLIENT, "Retail client"),
            (RoleName.BANKING_ADMIN, "Banking admin"),
        ):
            role = session.scalar(select(Role).where(Role.name == name))
            if role is None:
                role = Role(name=name, description=desc)
                session.add(role)
                session.flush()
                created_roles.append(role.id)
            roles[name] = role

        owner = User(
            email=f"p45-owner-{suffix}@example.test",
            password_hash="hash-owner",
            role_id=roles[RoleName.BANKING_CLIENT].id,
        )
        admin1 = User(
            email=f"p45-admin1-{suffix}@example.test",
            password_hash="hash-admin1",
            role_id=roles[RoleName.BANKING_ADMIN].id,
        )
        admin2 = User(
            email=f"p45-admin2-{suffix}@example.test",
            password_hash="hash-admin2",
            role_id=roles[RoleName.BANKING_ADMIN].id,
        )
        session.add_all([owner, admin1, admin2])
        session.flush()
        customer = Customer(
            user_id=owner.id,
            pdi=f"PDI-45C-{suffix}",
            first_name="Concurrent",
            last_name="Customer",
        )
        session.add(customer)
        session.flush()
        account = Account(
            customer_id=customer.id,
            account_number=f"TN5945C{suffix}01",
            account_type=AccountType.CHECKING,
            currency="TND",
            balance=Decimal("100.00"),
            status=AccountStatus.ACTIVE,
        )
        session.add(account)
        session.flush()
        card = Card(
            account_id=account.id,
            masked_number="**** **** **** 4321",
            card_type=CardType.DEBIT,
            expiration_month=11,
            expiration_year=2030,
            status=CardStatus.ACTIVE,
        )
        session.add(card)
        session.flush()
        request = CardRequest(
            card_id=card.id,
            customer_id=customer.id,
            request_type=CardRequestType.BLOCK,
            reason="Concurrent approval test",
            status=CardRequestStatus.PENDING_ADMIN_APPROVAL,
        )
        session.add(request)
        session.commit()
        return {
            "session": session,
            "created_roles": created_roles,
            "owner": owner,
            "admin1": admin1,
            "admin2": admin2,
            "customer": customer,
            "account": account,
            "card": card,
            "request": request,
        }
    except Exception:
        session.rollback()
        session.close()
        raise


def _cleanup_committed_card_request(pg_engine, data) -> None:
    session = Session(bind=pg_engine)
    try:
        approval_ids = list(
            session.scalars(
                select(Approval.id).where(Approval.card_request_id == data["request"].id)
            ).all()
        )
        for approval_id in approval_ids:
            approval = session.get(Approval, approval_id)
            if approval is not None:
                session.delete(approval)
        card_request = session.get(CardRequest, data["request"].id)
        if card_request is not None:
            session.delete(card_request)
        card = session.get(Card, data["card"].id)
        if card is not None:
            session.delete(card)
        account = session.get(Account, data["account"].id)
        if account is not None:
            session.delete(account)
        customer = session.get(Customer, data["customer"].id)
        if customer is not None:
            session.delete(customer)
        for user in (data["owner"], data["admin1"], data["admin2"]):
            persisted = session.get(User, user.id)
            if persisted is not None:
                session.delete(persisted)
        for role_id in data["created_roles"]:
            role = session.get(Role, role_id)
            if role is not None:
                session.delete(role)
        session.commit()
    finally:
        session.close()


def test_concurrent_admin_decisions_have_exactly_one_winner_pg(
    pg_engine, monkeypatch
) -> None:
    data = _seed_committed_card_request(pg_engine)
    results: dict[str, object] = {}

    # Keep the concurrency test focused on business-state atomicity; audit rows
    # are covered by the rolled-back API tests above and are disabled here so
    # committed cleanup remains possible.
    monkeypatch.setattr(AuditRepository, "record", lambda self, **kwargs: None)

    def _decide(key: str, reviewer_id: uuid.UUID) -> None:
        session = Session(bind=pg_engine)
        try:
            service = ApprovalService(
                session, ApprovalRepository(session), AuditRepository(session)
            )
            results[key] = service.approve(
                target_id=data["request"].id,
                reviewer_user_id=reviewer_id,
            )
        except Exception as exc:  # noqa: BLE001 - capture race outcome
            results[key] = exc
        finally:
            session.close()

    threads = [
        threading.Thread(target=_decide, args=("admin1", data["admin1"].id)),
        threading.Thread(target=_decide, args=("admin2", data["admin2"].id)),
    ]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        outcomes = list(results.values())
        successes = [r for r in outcomes if not isinstance(r, Exception)]
        conflicts = [r for r in outcomes if isinstance(r, ConflictError)]
        assert len(successes) == 1
        assert len(conflicts) == 1

        check = Session(bind=pg_engine)
        try:
            card = check.get(Card, data["card"].id)
            card_request = check.get(CardRequest, data["request"].id)
            approvals = list(
                check.scalars(
                    select(Approval).where(
                        Approval.card_request_id == data["request"].id
                    )
                ).all()
            )
            assert card is not None and card.status == CardStatus.BLOCKED
            assert card_request is not None
            assert card_request.status == CardRequestStatus.EXECUTED
            assert len(approvals) == 1
            assert approvals[0].decision == ApprovalDecision.APPROVED
        finally:
            check.close()
    finally:
        _cleanup_committed_card_request(pg_engine, data)
        data["session"].close()
