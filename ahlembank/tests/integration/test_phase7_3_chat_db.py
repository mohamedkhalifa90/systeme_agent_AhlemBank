"""Phase 7.3 PostgreSQL integration tests — chat endpoint + Coordinator.

The REAL endpoint, repositories, service and persistence run against
PostgreSQL; only the LangGraph coordinator is faked (injected through the
``get_chat_service`` dependency override) so no LLM/MCP is required.

Skipped cleanly when TEST_DATABASE_URL / DATABASE_URL is not configured.
"""

from __future__ import annotations

import os
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app.core.model_registry  # noqa: F401

from app.agents.auth import AgentAuthContext
from app.agents.state import WorkflowStatus
from app.api.dependencies import (
    CurrentUserContext,
    get_agent_auth_context,
    get_current_user,
    get_db,
)
from app.identity.models import Customer, Role, RoleName, User
from app.main import create_app
from app.memory.short_term.chat_service import ConversationChatService
from app.memory.short_term.models import Conversation, Message, MessageRole
from app.memory.short_term.repository import (
    ConversationRepository,
    MessageRepository,
)
from app.memory.short_term.router import get_chat_service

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


class _FakeSnapshot:
    def __init__(self, values):
        self.values = values


class _FakeGraph:
    """CompiledStateGraph stand-in recording invocations."""

    def __init__(self, result):
        self._result = result
        self._snapshot: dict = {}
        self.calls: list[dict] = []

    async def aget_state(self, config):
        return _FakeSnapshot(dict(self._snapshot))

    async def ainvoke(self, state, config):
        self.calls.append({"state": state, "config": config})
        self._snapshot = dict(self._result)
        return self._result


@asynccontextmanager
async def _fake_checkpointer():
    yield object()


_COMPLETED = {
    "workflow_status": WorkflowStatus.COMPLETED,
    "final_response": "Voici le resultat.",
    "detected_intent": "ACCOUNT_QUERY",
}


def _seed_two_customers(session: Session):
    suffix = uuid.uuid4().hex[:8]
    role = session.scalar(select(Role).where(Role.name == RoleName.BANKING_CLIENT))
    if role is None:
        role = Role(name=RoleName.BANKING_CLIENT, description="Retail client")
        session.add(role)
        session.flush()

    user_a = User(email=f"p73-a-{suffix}@example.test", password_hash="hash-a", role_id=role.id)
    user_b = User(email=f"p73-b-{suffix}@example.test", password_hash="hash-b", role_id=role.id)
    session.add_all([user_a, user_b])
    session.flush()

    cust_a = Customer(user_id=user_a.id, pdi=f"PDI-73A-{suffix}", first_name="A", last_name="Test")
    cust_b = Customer(user_id=user_b.id, pdi=f"PDI-73B-{suffix}", first_name="B", last_name="Test")
    session.add_all([cust_a, cust_b])
    session.commit()
    return user_a, cust_a, user_b, cust_b


def _client_for(db_session: Session, user: User, customer: Customer,
                graph: _FakeGraph,
                raise_server_exceptions: bool = True) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: CurrentUserContext(
        user_id=user.id,
        role=RoleName.BANKING_CLIENT.value,
        pdi=customer.pdi,
        customer_id=customer.id,
    )

    agent_ctx = AgentAuthContext(
        user_id=user.id,
        role=RoleName.BANKING_CLIENT.value,
        access_token="test-token",
        customer_id=customer.id,
        pdi=customer.pdi,
    )
    app.dependency_overrides[get_agent_auth_context] = lambda: agent_ctx

    svc = ConversationChatService(
        db_session,
        ConversationRepository(db_session),
        MessageRepository(db_session),
        graph_factory=lambda cp: graph,
        checkpointer_factory=_fake_checkpointer,
    )
    app.dependency_overrides[get_chat_service] = lambda: svc
    return TestClient(
        app, raise_server_exceptions=raise_server_exceptions
    )


def test_chat_turn_persists_messages_and_ownership_pg(db_session: Session) -> None:
    user_a, cust_a, user_b, cust_b = _seed_two_customers(db_session)
    graph = _FakeGraph(dict(_COMPLETED))
    client_a = _client_for(db_session, user_a, cust_a, graph)
    client_b = _client_for(db_session, user_b, cust_b, _FakeGraph(dict(_COMPLETED)))

    created = client_a.post("/api/v1/conversations", json={"title": "Chat"})
    assert created.status_code == 201
    conv_id = created.json()["id"]

    # Send a message -> 201 with both persisted messages
    resp = client_a.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "Bonjour"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["workflow_status"] == "COMPLETED"
    assert body["user_message"]["role"] == "USER"
    assert body["assistant_message"]["role"] == "ASSISTANT"
    assert body["assistant_message"]["content"] == "Voici le resultat."

    # thread_id == conversation.id, single HumanMessage injected
    call = graph.calls[0]
    assert call["config"]["configurable"]["thread_id"] == conv_id
    assert len(call["state"]["messages"]) == 1

    # History endpoint shows both persisted messages. Strict ordering is
    # not assertable here: join_transaction_mode makes every row share the
    # outer transaction's func.now(), so created_at ties and the id
    # tiebreak is a random UUID. In production each commit is its own
    # transaction with distinct timestamps (ordering covered by unit
    # tests with explicit timestamps).
    hist = client_a.get(f"/api/v1/conversations/{conv_id}/messages").json()
    assert hist["total"] == 2
    by_role = {m["role"]: m["content"] for m in hist["items"]}
    assert by_role == {"USER": "Bonjour", "ASSISTANT": "Voici le resultat."}

    # DB-level verification
    conv = db_session.scalar(
        select(Conversation).where(Conversation.id == uuid.UUID(conv_id)))
    assert conv.customer_id == cust_a.id
    persisted = db_session.scalars(
        select(Message).where(Message.conversation_id == conv.id)).all()
    assert {m.role for m in persisted} == {
        MessageRole.USER, MessageRole.ASSISTANT}

    # Cross-customer: B cannot message A's conversation -> 404, no rows
    resp_b = client_b.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "intrusion"},
    )
    assert resp_b.status_code == 404
    total = db_session.scalar(
        select(func.count()).select_from(Message)
        .where(Message.conversation_id == conv.id))
    assert total == 2


def test_no_open_transaction_during_graph_invocation_pg(
    db_session: Session,
) -> None:
    """Regression: the business session must not hold an open transaction
    while LangGraph/checkpointer work runs — an idle-in-transaction session
    can block saver.setup() DDL (CREATE INDEX CONCURRENTLY)."""
    user_a, cust_a, _, _ = _seed_two_customers(db_session)
    probes: dict[str, object] = {}

    class _ProbeGraph(_FakeGraph):
        async def ainvoke(self, state, config):
            probes["in_transaction"] = db_session.in_transaction()
            return await super().ainvoke(state, config)

    graph = _ProbeGraph(dict(_COMPLETED))
    client_a = _client_for(db_session, user_a, cust_a, graph)

    created = client_a.post("/api/v1/conversations", json={"title": "Tx"})
    conv_id = created.json()["id"]

    resp = client_a.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "Bonjour"},
    )
    assert resp.status_code == 201
    # No transaction held on the business session while the graph ran.
    assert probes["in_transaction"] is False
    # USER message attributes remain accessible after the extra commit
    # (expire_on_commit=False) — id/created_at populated for the response.
    user_msg = resp.json()["user_message"]
    assert user_msg["id"]
    assert user_msg["created_at"]


def test_user_message_persisted_when_graph_fails_pg(
    db_session: Session,
) -> None:
    """Graph failure → HTTP 500, USER message stays committed, no
    synthetic ASSISTANT reply."""
    user_a, cust_a, _, _ = _seed_two_customers(db_session)

    class _ExplodingGraph(_FakeGraph):
        async def ainvoke(self, state, config):
            raise RuntimeError("graph exploded")

    graph = _ExplodingGraph(dict(_COMPLETED))
    client_a = _client_for(
        db_session, user_a, cust_a, graph,
        raise_server_exceptions=False,
    )

    created = client_a.post("/api/v1/conversations", json={"title": "Err"})
    conv_id = created.json()["id"]

    resp = client_a.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "Bonjour"},
    )
    assert resp.status_code == 500

    conv = db_session.scalar(
        select(Conversation).where(Conversation.id == uuid.UUID(conv_id)))
    persisted = db_session.scalars(
        select(Message).where(Message.conversation_id == conv.id)
        .order_by(Message.created_at)).all()
    assert [m.role for m in persisted] == [MessageRole.USER]
    assert persisted[0].content == "Bonjour"


def test_chat_blank_content_rejected_422_pg(db_session: Session) -> None:
    user_a, cust_a, _, _ = _seed_two_customers(db_session)
    graph = _FakeGraph(dict(_COMPLETED))
    client_a = _client_for(db_session, user_a, cust_a, graph)

    created = client_a.post("/api/v1/conversations", json={})
    conv_id = created.json()["id"]

    assert client_a.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": "   "},
    ).status_code == 422
    assert client_a.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={"content": ""},
    ).status_code == 422
    assert graph.calls == []
