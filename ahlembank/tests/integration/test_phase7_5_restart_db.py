"""Phase 7.5 PostgreSQL integration test — restart recovery.

Proves that an interrupted multi-turn clarification workflow resumes
after the application-level checkpointer lifecycle is destroyed and
recreated (simulated FastAPI restart):

- REAL AsyncPostgresSaver checkpoints (same DATABASE_URL as the app).
- REAL ConversationChatService + REAL Coordinator/Banking-Operations
  graphs — only the LLM and the MCP boundary are scripted fakes.
- REAL PostgreSQL conversation/message persistence (savepoint-isolated).

Scenario: turn 1 "virement de 300 TND" → clarify (pending_operation
checkpointed) → stop shared saver → start a NEW saver → new service →
turn 2 supplies account + beneficiary → merged args → prepare_transfer
exactly once → PENDING_CLIENT_CONFIRMATION. Nothing is executed.

This validates NOMINAL restart recovery (clean shutdown between turns).
It does NOT cover crash recovery in the middle of an MCP write — that
idempotency window is documented as a known limitation.

Skipped cleanly when TEST_DATABASE_URL / DATABASE_URL is not configured.
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app.core.model_registry  # noqa: F401

from app.agents import checkpoints
from app.agents.auth import AgentAuthContext
from app.agents.banking_operations.agent import BankingOperationsAgent
from app.agents.banking_operations.nodes import (
    build_banking_operations_graph,
)
from app.agents.coordinator.nodes import build_coordinator_graph
from app.agents.pending_operation import get_pending_operation
from app.agents.state import ToolResult
from app.core.config import Settings
from app.identity.models import Customer, Role, RoleName, User
from app.memory.short_term.chat_service import ConversationChatService
from app.memory.short_term.models import Conversation, Message, MessageRole
from app.memory.short_term.repository import (
    ConversationRepository,
    MessageRepository,
)

TEST_DB_URL = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not TEST_DB_URL,
    reason="TEST_DATABASE_URL / DATABASE_URL not set; skipping live PostgreSQL tests.",
)

USER_ID = uuid.uuid4()
CUST_ID = uuid.uuid4()
ACC_UUID = str(uuid.uuid4())
BEN_UUID = str(uuid.uuid4())

_CHECKPOINT_TABLES = (
    "checkpoint_writes",
    "checkpoint_blobs",
    "checkpoints",
)


# ---------- Fixtures (same savepoint isolation as 7.3 tests) ----------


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


def _seed_customer(session: Session) -> Customer:
    suffix = uuid.uuid4().hex[:8]
    role = session.scalar(select(Role).where(Role.name == RoleName.BANKING_CLIENT))
    if role is None:
        role = Role(name=RoleName.BANKING_CLIENT, description="Retail client")
        session.add(role)
        session.flush()
    user = User(
        email=f"p75-{suffix}@example.test",
        password_hash="hash",
        role_id=role.id,
    )
    session.add(user)
    session.flush()
    customer = Customer(
        user_id=user.id,
        pdi=f"PDI-75-{suffix}",
        first_name="Restart",
        last_name="Test",
    )
    customer.id = CUST_ID
    session.add(customer)
    session.commit()
    return customer


# ---------- Scripted LLM / MCP fakes (same contract as 7.4 tests) ----------


class _ScriptedLLM:
    """Dispatches complete_json by system prompt (classifier vs planner)."""

    def __init__(self, classify_plans, op_plans, synth="Transfer prepared."):
        self._classify = list(classify_plans)
        self._ops = list(op_plans)
        self._synth = synth

    async def complete_json(self, system, user, **kwargs):
        if "intent classifier" in system:
            return self._classify.pop(0)
        return self._ops.pop(0)

    async def complete(self, system, user, **kwargs):
        return self._synth


class _FakeAdapter:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []

    async def invoke(self, tool_name, arguments):
        self.calls.append((tool_name, dict(arguments or {})))
        if tool_name == "get_accounts":
            return ToolResult(
                tool_name=tool_name,
                raw={"structured": {"items": [
                    {"id": ACC_UUID, "account_number": "TN-E2E-CHK-001"}]}})
        if tool_name == "get_beneficiaries":
            return ToolResult(
                tool_name=tool_name,
                raw={"structured": {"items": [
                    {"id": BEN_UUID, "name": "Sami Ben Ali"}]}})
        if tool_name == "prepare_transfer":
            args = arguments or {}
            return ToolResult(
                tool_name=tool_name,
                raw={"structured": {
                    "id": str(uuid.uuid4()),
                    "status": "PENDING_CLIENT_CONFIRMATION",
                    "confirmation_version": 1,
                    "source_account_id": args.get("source_account_id"),
                    "beneficiary_id": args.get("beneficiary_id"),
                    "amount": str(args.get("amount")),
                    "currency": "TND",
                }})
        return ToolResult(tool_name=tool_name, is_error=True,
                          summary="unexpected tool")


async def _ai_node(state):
    from app.agents.state import WorkflowStatus

    return {"final_response": "ai answer",
            "workflow_status": WorkflowStatus.COMPLETED}


def _route_transfer():
    return {"action": "route", "intent": "TRANSFER_PREPARE",
            "target_agent": "banking_operations"}


def _agent_ctx(customer: Customer) -> AgentAuthContext:
    return AgentAuthContext(
        user_id=USER_ID, role="BANKING_CLIENT",
        access_token="test-token", customer_id=customer.id,
        pdi=customer.pdi,
    )


# ---------- The restart-recovery scenario ----------


def test_interrupted_transfer_resumes_after_checkpointer_restart(
    db_session: Session, pg_engine,
) -> None:
    async def scenario() -> None:
        customer = _seed_customer(db_session)
        conv = Conversation(
            id=uuid.uuid4(), customer_id=customer.id, title="Restart"
        )
        db_session.add(conv)
        db_session.commit()
        thread_id = str(conv.id)

        llm = _ScriptedLLM(
            classify_plans=[_route_transfer(), _route_transfer()],
            op_plans=[
                # Turn 1 — clarify with the known amount (Phase 7.4 prompt).
                {"action": "clarify", "tool_name": "prepare_transfer",
                 "arguments": {"amount": "300"},
                 "clarification_question":
                     "Please provide the source account and beneficiary."},
                # Turn 2 — fresh args; amount must come from pending merge.
                {"action": "tool_call", "tool_name": "prepare_transfer",
                 "arguments": {
                     "source_account_id": "TN-E2E-CHK-001",
                     "beneficiary_id": "Sami Ben Ali"}},
            ],
        )
        adapter = _FakeAdapter()
        ops_graph = build_banking_operations_graph(
            agent=BankingOperationsAgent(llm=llm, adapter=adapter)
        )
        graphs: list = []

        def graph_factory(cp):
            g = build_coordinator_graph(
                llm=llm, account_intelligence=_ai_node,
                banking_operations=ops_graph, checkpointer=cp)
            graphs.append(g)
            return g

        @asynccontextmanager
        async def cp_factory():
            saver = checkpoints.get_shared_agent_checkpointer()
            assert saver is not None
            yield saver

        def make_service() -> ConversationChatService:
            # NEW service instance per "process" — repositories re-bound.
            return ConversationChatService(
                db_session,
                ConversationRepository(db_session),
                MessageRepository(db_session),
                graph_factory=graph_factory,
                checkpointer_factory=cp_factory,
            )

        settings = Settings(
            DATABASE_URL=TEST_DB_URL,
            AGENT_CHECKPOINT_BACKEND="postgres",
        )
        await checkpoints.stop_agent_checkpointer()  # defensive reset
        saver_v1 = await checkpoints.start_agent_checkpointer(settings)
        try:
            # ---- Turn 1: original request, clarification pending ----
            svc1 = make_service()
            out1 = await svc1.send_message(
                conversation_id=conv.id, customer_id=customer.id,
                content="Je souhaite effectuer un virement de 300 TND.",
                agent_ctx=_agent_ctx(customer),
            )
            assert out1.workflow_status == "AWAITING_CLARIFICATION"
            assert "source account" in (
                out1.clarification_question or "").lower()

            state1 = (
                await graphs[-1].aget_state(
                    {"configurable": {"thread_id": thread_id}})
            ).values
            pending1 = get_pending_operation(state1)
            assert pending1.get("intent") == "TRANSFER_PREPARE"
            assert pending1.get("tool_name") == "prepare_transfer"
            assert "virement" in (pending1.get("original_request") or "")
            assert pending1.get("collected_args", {}).get("amount") == "300"

            # ---- Simulated restart: destroy + recreate checkpointer ----
            await checkpoints.stop_agent_checkpointer()
            saver_v2 = await checkpoints.start_agent_checkpointer(settings)
            assert saver_v2 is not saver_v1  # genuinely new lifecycle

            # ---- Turn 2 on the "restarted" application ----
            svc2 = make_service()
            out2 = await svc2.send_message(
                conversation_id=conv.id, customer_id=customer.id,
                content=(
                    "Utilise mon compte courant TN-E2E-CHK-001 "
                    "et le bénéficiaire Sami Ben Ali."
                ),
                agent_ctx=_agent_ctx(customer),
            )

            # Workflow completed; nothing executed.
            assert out2.workflow_status == "COMPLETED"

            prepares = [
                c for c in adapter.calls if c[0] == "prepare_transfer"
            ]
            assert len(prepares) == 1
            args = prepares[0][1]
            # Original amount preserved via pending_operation merge.
            assert "300" in str(args.get("amount"))
            # Entity references resolved to internal UUIDs.
            assert args.get("source_account_id") == ACC_UUID
            assert args.get("beneficiary_id") == BEN_UUID
            # No confirm/execute tool was ever invoked.
            invoked = {name for name, _ in adapter.calls}
            assert "confirm_transfer" not in invoked
            assert "execute_transfer" not in invoked

            # Pending operation cleared after successful completion.
            state2 = (
                await graphs[-1].aget_state(
                    {"configurable": {"thread_id": thread_id}})
            ).values
            assert get_pending_operation(state2) == {}

            # Both turns persisted. Strict ordering is not assertable in
            # savepoint mode (shared func.now() + random UUID tiebreak —
            # documented 7.2/7.3 caveat); assert the role multiset instead.
            rows = db_session.scalars(
                select(Message)
                .where(Message.conversation_id == conv.id)
            ).all()
            roles = sorted(m.role.value for m in rows)
            assert roles == [
                "ASSISTANT", "ASSISTANT", "USER", "USER",
            ]
            user_texts = sorted(
                m.content for m in rows if m.role == MessageRole.USER
            )
            assert user_texts == [
                "Je souhaite effectuer un virement de 300 TND.",
                "Utilise mon compte courant TN-E2E-CHK-001 "
                "et le bénéficiaire Sami Ben Ali.",
            ]
        finally:
            await checkpoints.stop_agent_checkpointer()
            # Checkpoint rows are committed outside the savepoint test
            # transaction — remove only this test's thread_id rows.
            with pg_engine.begin() as conn:
                for table in _CHECKPOINT_TABLES:
                    conn.execute(
                        text(f"DELETE FROM {table} WHERE thread_id = :tid"),
                        {"tid": thread_id},
                    )

    # psycopg async requires a selector loop on Windows (no Proactor).
    asyncio.run(
        scenario(),
        loop_factory=asyncio.SelectorEventLoop,
    )
