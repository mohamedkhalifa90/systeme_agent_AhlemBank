"""Phase 7.2 PostgreSQL integration tests — Conversations API.

Covers CRUD, message history ordering, and cross-customer ownership
isolation (foreign conversations must resolve to 404, never leak).

Uses join_transaction_mode="create_savepoint" so service commits release
savepoints and the outer transaction ALWAYS rolls back cleanly.

Skipped cleanly when TEST_DATABASE_URL / DATABASE_URL is not configured.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.dependencies import CurrentUserContext, get_current_user, get_db
from app.identity.models import Customer, Role, RoleName, User
from app.main import create_app
from app.memory.short_term.models import Conversation, Message, MessageRole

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


def _seed_two_customers(session: Session):
    suffix = uuid.uuid4().hex[:8]
    role = session.scalar(select(Role).where(Role.name == RoleName.BANKING_CLIENT))
    if role is None:
        role = Role(name=RoleName.BANKING_CLIENT, description="Retail client")
        session.add(role)
        session.flush()

    user_a = User(email=f"p72-a-{suffix}@example.test", password_hash="hash-a", role_id=role.id)
    user_b = User(email=f"p72-b-{suffix}@example.test", password_hash="hash-b", role_id=role.id)
    session.add_all([user_a, user_b])
    session.flush()

    cust_a = Customer(user_id=user_a.id, pdi=f"PDI-72A-{suffix}", first_name="A", last_name="Test")
    cust_b = Customer(user_id=user_b.id, pdi=f"PDI-72B-{suffix}", first_name="B", last_name="Test")
    session.add_all([cust_a, cust_b])
    session.commit()
    return user_a, cust_a, user_b, cust_b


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


def _add_message(session: Session, conversation_id, role, content, *,
                 created_at=None):
    msg = Message(conversation_id=conversation_id, role=role, content=content)
    if created_at is not None:
        # Explicit timestamps keep ordering deterministic within one test
        # transaction (func.now() is identical for the whole transaction).
        msg.created_at = created_at
    session.add(msg)
    session.flush()
    return msg


def test_conversations_crud_and_ownership_pg(db_session: Session) -> None:
    user_a, cust_a, user_b, cust_b = _seed_two_customers(db_session)
    client_a = _client_for(db_session, user_a, cust_a)
    client_b = _client_for(db_session, user_b, cust_b)

    # Create with explicit title
    created = client_a.post(
        "/api/v1/conversations", json={"title": "  Mes comptes  "})
    assert created.status_code == 201
    body = created.json()
    conv_a_id = uuid.UUID(body["id"])
    assert body["title"] == "Mes comptes"
    assert "customer_id" not in body  # never exposed

    # Create with default title
    defaulted = client_a.post("/api/v1/conversations", json={})
    assert defaulted.status_code == 201
    assert defaulted.json()["title"] == "New conversation"

    # Title too long -> 422
    assert (
        client_a.post(
            "/api/v1/conversations", json={"title": "x" * 201}).status_code
        == 422
    )

    # List isolation: A sees 2, B sees 0
    list_a = client_a.get("/api/v1/conversations").json()
    assert list_a["total"] == 2
    assert all("customer_id" not in item for item in list_a["items"])
    assert client_b.get("/api/v1/conversations").json()["total"] == 0

    # Foreign conversation: messages + delete must 404 for B
    assert (
        client_b.get(f"/api/v1/conversations/{conv_a_id}/messages").status_code
        == 404
    )
    assert client_b.delete(f"/api/v1/conversations/{conv_a_id}").status_code == 404
    # A's conversation untouched
    assert client_a.get(f"/api/v1/conversations/{conv_a_id}/messages").status_code == 200

    # Persisted ownership in DB
    persisted = db_session.scalar(
        select(Conversation).where(Conversation.id == conv_a_id))
    assert persisted.customer_id == cust_a.id

    # Delete owned -> 204, messages cascade
    assert client_a.delete(f"/api/v1/conversations/{conv_a_id}").status_code == 204
    assert db_session.scalar(
        select(Conversation).where(Conversation.id == conv_a_id)) is None
    assert client_a.get("/api/v1/conversations").json()["total"] == 1


def test_conversation_messages_history_ordering_pg(db_session: Session) -> None:
    user_a, cust_a, _, _ = _seed_two_customers(db_session)
    client_a = _client_for(db_session, user_a, cust_a)

    created = client_a.post("/api/v1/conversations", json={"title": "Chat"})
    conv_id = uuid.UUID(created.json()["id"])

    # Seed ordered turns directly (message-sending endpoint is a later phase).
    # Explicit increasing timestamps simulate separate request commits —
    # func.now() is transaction-scoped and would tie all three rows.
    from datetime import datetime, timedelta, timezone
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    turns = [
        (MessageRole.USER, "Bonjour"),
        (MessageRole.ASSISTANT, "Bonjour, comment puis-je aider ?"),
        (MessageRole.USER, "Mon solde ?"),
    ]
    for i, (role, content) in enumerate(turns):
        _add_message(db_session, conv_id, role, content,
                     created_at=base + timedelta(seconds=i))

    resp = client_a.get(f"/api/v1/conversations/{conv_id}/messages")
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert resp.json()["total"] == 3
    assert [m["role"] for m in items] == ["USER", "ASSISTANT", "USER"]
    assert [m["content"] for m in items] == [
        "Bonjour", "Bonjour, comment puis-je aider ?", "Mon solde ?"]
    # chronological: created_at non-decreasing
    stamps = [m["created_at"] for m in items]
    assert stamps == sorted(stamps)

    # limit param bounds the history
    limited = client_a.get(
        f"/api/v1/conversations/{conv_id}/messages?limit=2").json()
    assert limited["total"] == 2

    # unknown conversation -> 404
    assert (
        client_a.get(f"/api/v1/conversations/{uuid.uuid4()}/messages")
        .status_code == 404
    )
