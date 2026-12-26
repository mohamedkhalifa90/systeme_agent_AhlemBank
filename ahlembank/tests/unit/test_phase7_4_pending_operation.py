"""Phase 7.3-fix unit tests — multi-turn clarification context preservation.

Runs the REAL Coordinator graph (intake → classify → banking_operations
subgraph → synthesis) with scripted fake LLM plans and a fake MCP adapter,
persisted through ConversationChatService + a shared MemorySaver — the
exact three-turn transfer scenario from the E2E bug report.

No live DB, no LLM, no MCP, no credentials.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app.core.model_registry  # noqa: F401

from app.agents.auth import AgentAuthContext
from app.agents.banking_operations.agent import (
    BankingOperationsAgent,
    _merge_pending_args,
)
from app.agents.banking_operations.nodes import (
    build_banking_operations_graph,
)
from app.agents.coordinator.nodes import build_coordinator_graph
from app.agents.pending_operation import (
    build_pending_update,
    clear_pending_update,
    get_pending_operation,
)
from app.agents.state import AgentIntent, ToolResult, WorkflowStatus
from app.memory.short_term.chat_service import ConversationChatService
from app.memory.short_term.models import Conversation, MessageRole

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
CUST_A = uuid.uuid4()
USER_ID = uuid.uuid4()
ACC_UUID = str(uuid.uuid4())
BEN_UUID = str(uuid.uuid4())


def _ctx() -> AgentAuthContext:
    return AgentAuthContext(
        user_id=USER_ID, role="BANKING_CLIENT",
        access_token="tok", customer_id=CUST_A, pdi="PDI-T",
    )


# ---------- Fakes ----------


class _FakeDB:
    def flush(self): pass
    def commit(self): pass
    def rollback(self): pass
    def refresh(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = NOW
        if getattr(obj, "updated_at", None) is None:
            obj.updated_at = NOW


class _FakeConvRepo:
    def __init__(self):
        self.items = {}

    def get_by_id_for_customer(self, cid, customer_id):
        c = self.items.get(cid)
        return c if c is not None and c.customer_id == customer_id else None


class _FakeMsgRepo:
    def __init__(self):
        self.items = []

    def add(self, message):
        self.items.append(message)
        return message


class _ScriptedLLM:
    """Dispatches complete_json by system prompt (classifier vs planner)."""

    def __init__(self, classify_plans, op_plans, synth="Transfer prepared."):
        self._classify = list(classify_plans)
        self._ops = list(op_plans)
        self._synth = synth
        self.classify_prompts: list[str] = []
        self.ops_prompts: list[str] = []

    async def complete_json(self, system, user, **kwargs):
        if "intent classifier" in system:
            self.classify_prompts.append(user)
            return self._classify.pop(0)
        self.ops_prompts.append(user)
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
                    "amount": args.get("amount"),
                    "currency": "TND",
                }})
        return ToolResult(tool_name=tool_name, is_error=True,
                          summary="unexpected tool")


def _route_transfer():
    return {"action": "route", "intent": "TRANSFER_PREPARE",
            "target_agent": "banking_operations"}


async def _ai_node(state):
    return {"final_response": "ai answer",
            "workflow_status": WorkflowStatus.COMPLETED}


def _build(classify_plans, op_plans):
    """Real coordinator + real ops subgraph; shared MemorySaver."""
    saver = MemorySaver()
    llm = _ScriptedLLM(classify_plans, op_plans)
    adapter = _FakeAdapter()
    ops = build_banking_operations_graph(
        agent=BankingOperationsAgent(llm=llm, adapter=adapter))
    graph = build_coordinator_graph(
        llm=llm, account_intelligence=_ai_node,
        banking_operations=ops, checkpointer=saver)

    conv_repo, msg_repo = _FakeConvRepo(), _FakeMsgRepo()

    @asynccontextmanager
    async def cp_factory():
        yield saver

    svc = ConversationChatService(
        _FakeDB(), conv_repo, msg_repo,
        graph_factory=lambda cp: graph,
        checkpointer_factory=cp_factory,
    )
    conv = Conversation(id=uuid.uuid4(), customer_id=CUST_A, title="t")
    conv.created_at = NOW
    conv.updated_at = NOW
    conv_repo.items[conv.id] = conv
    return svc, conv, graph, saver, llm, adapter, msg_repo


def _send(svc, conv, text):
    return asyncio.run(svc.send_message(
        conversation_id=conv.id, customer_id=CUST_A,
        content=text, agent_ctx=_ctx()))


def _state(graph, saver, conv):
    return asyncio.run(graph.aget_state(
        {"configurable": {"thread_id": str(conv.id)}})).values


# ---------- Three-turn regression scenario ----------


def test_three_turn_transfer_clarification_preserves_context():
    svc, conv, graph, saver, llm, adapter, msg_repo = _build(
        classify_plans=[
            _route_transfer(),   # turn 1
            _route_transfer(),   # turn 2
            {"action": "clarify",   # turn 3 — AMBIGUOUS: must resume
             "clarification_question": "What do you mean?"},
        ],
        op_plans=[
            {"action": "clarify", "tool_name": "prepare_transfer",
             "clarification_question":
                 "Please provide the source account and beneficiary."},
            {"action": "tool_call", "tool_name": "prepare_transfer",
             "arguments": {
                 "source_account_id": "TN-E2E-CHK-001",
                 "beneficiary_id": "Sami Ben Ali"}},
            {"action": "tool_call", "tool_name": "prepare_transfer",
             "arguments": {"amount": "200"}},
        ],
    )

    # Turn 1 — original request, missing source/beneficiary/amount context
    out1 = _send(svc, conv, "Je souhaite effectuer un virement de 200 TND.")
    assert out1.workflow_status == "AWAITING_CLARIFICATION"

    # Turn 2 — supplies account + beneficiary; amount still missing
    out2 = _send(svc, conv,
                 "Utilise mon compte courant TN-E2E-CHK-001 "
                 "et le bénéficiaire Sami Ben Ali.")
    assert out2.workflow_status == "AWAITING_CLARIFICATION"

    # Turn 3 — ambiguous classifier output; deterministic resume must
    # still route TRANSFER_PREPARE and merge the collected arguments.
    out3 = _send(svc, conv, "Le montant est de 200 TND.")
    assert out3.workflow_status == "COMPLETED"

    # Exactly one prepare_transfer — never confirm/execute anything.
    prepares = [c for c in adapter.calls if c[0] == "prepare_transfer"]
    assert len(prepares) == 1
    args = prepares[0][1]
    assert args["amount"] == "200"
    assert args["source_account_id"] == ACC_UUID      # resolved UUID
    assert args["beneficiary_id"] == BEN_UUID         # resolved UUID
    assert not any(c[0] in ("confirm_transfer",
                            "execute_transfer")
                   for c in adapter.calls)

    # pending_operation cleared after successful completion.
    state = _state(graph, saver, conv)
    assert state.get("pending_operation") is None
    assert state.get("pending_transfer_id") is not None

    # The classifier on turn 3 saw the enriched context.
    turn3_prompt = llm.classify_prompts[2]
    assert "Original request: Je souhaite effectuer un virement" in turn3_prompt
    assert "Already provided:" in turn3_prompt
    assert "TN-E2E-CHK-001" in turn3_prompt
    assert "Customer reply: Le montant est de 200 TND." in turn3_prompt

    # Six messages persisted: U/A × 3 turns.
    assert [m.role for m in msg_repo.items] == [
        MessageRole.USER, MessageRole.ASSISTANT,
        MessageRole.USER, MessageRole.ASSISTANT,
        MessageRole.USER, MessageRole.ASSISTANT,
    ]


# ---------- Pending lifecycle unit tests ----------


def test_merge_pending_args_new_overrides_and_empty_preserves():
    state = {
        "pending_operation": {
            "tool_name": "prepare_transfer",
            "collected_args": {
                "amount": "200", "source_account_id": "ACC-1"},
        },
    }
    merged = _merge_pending_args(
        state, "prepare_transfer",
        {"amount": "300", "beneficiary_id": "Ben"})
    assert merged["amount"] == "300"          # new wins
    assert merged["source_account_id"] == "ACC-1"  # collected kept
    assert merged["beneficiary_id"] == "Ben"
    # empty fresh value must not erase collected
    merged2 = _merge_pending_args(
        state, "prepare_transfer", {"amount": ""})
    assert merged2["amount"] == "200"


def test_merge_pending_args_different_tool_no_merge():
    state = {"pending_operation": {
        "tool_name": "prepare_transfer",
        "collected_args": {"amount": "200"}}}
    raw = {"transfer_id": "abc"}
    assert _merge_pending_args(state, "cancel_transfer", raw) is raw
    assert _merge_pending_args(state, "prepare_transfer", "junk") == "junk"


def test_pending_update_preserves_original_request():
    state = {"user_request": "first request",
             "pending_operation": {
                 "original_request": "first request",
                 "tool_name": "prepare_transfer",
                 "collected_args": {"amount": "200"},
             }}
    upd = build_pending_update(
        state, tool_name="prepare_transfer",
        collected_args={"amount": "200", "beneficiary_id": "B"},
        missing_args=["source_account_id"], question="Source?")
    po = upd["pending_operation"]
    assert po["original_request"] == "first request"
    assert po["collected_args"]["beneficiary_id"] == "B"
    assert po["missing_args"] == ["source_account_id"]


def test_topic_change_clears_pending_operation():
    """A confident route to a different intent wipes pending context."""
    svc, conv, graph, saver, llm, adapter, _ = _build(
        classify_plans=[
            _route_transfer(),
            {"action": "route", "intent": "ACCOUNT_QUERY",
             "target_agent": "account_intelligence"},
        ],
        op_plans=[
            {"action": "clarify", "tool_name": "prepare_transfer",
             "clarification_question": "Source and beneficiary?"},
        ],
    )
    _send(svc, conv, "virement de 200 TND")
    out = _send(svc, conv, "en fait, quel est mon solde ?")
    assert out.workflow_status == "COMPLETED"
    state = _state(graph, saver, conv)
    assert state.get("pending_operation") is None
    assert not any(c[0] == "prepare_transfer" for c in adapter.calls)


def test_ambiguous_reply_never_erases_pending():
    """Repeated clarify outcomes keep the pending operation alive."""
    svc, conv, graph, saver, llm, adapter, _ = _build(
        classify_plans=[
            _route_transfer(),
            {"action": "clarify", "clarification_question": "??"},
            {"action": "clarify", "clarification_question": "??"},
        ],
        op_plans=[
            {"action": "clarify", "tool_name": "prepare_transfer",
             "clarification_question": "Source and beneficiary?"},
            {"action": "clarify", "tool_name": "prepare_transfer",
             "clarification_question": "And the amount?"},
            {"action": "clarify", "tool_name": "prepare_transfer",
             "clarification_question": "Amount please?"},
        ],
    )
    _send(svc, conv, "virement")
    _send(svc, conv, "euh")
    out = _send(svc, conv, "200")
    assert out.workflow_status == "AWAITING_CLARIFICATION"
    state = _state(graph, saver, conv)
    pending = state.get("pending_operation")
    assert pending is not None
    assert pending["intent"] == "TRANSFER_PREPARE"
    assert pending["tool_name"] == "prepare_transfer"


def test_state_contains_no_secrets():
    """pending_operation holds business data only — no tokens/identity."""
    svc, conv, graph, saver, llm, adapter, _ = _build(
        classify_plans=[_route_transfer()],
        op_plans=[{"action": "clarify", "tool_name": "prepare_transfer",
                   "clarification_question": "Details?"}],
    )
    _send(svc, conv, "virement de 100 TND")
    state = _state(graph, saver, conv)
    blob = str(state.get("pending_operation"))
    assert "tok" not in blob
    assert str(USER_ID) not in blob
    assert CUST_A.hex not in blob.replace("-", "")
    from app.agents.state import assert_state_safe
    assert_state_safe({k: v for k, v in state.items() if v is not None})


def test_clear_pending_update_shape():
    assert clear_pending_update() == {"pending_operation": None}
    assert get_pending_operation({}) == {}
    assert get_pending_operation(
        {"pending_operation": "junk"}) == {}


# ---------- Real-Groq-behavior regressions (E2E failure fix) ----------


def test_clarify_with_partial_arguments_collects_amount():
    """A) Realistic Groq clarify that still emits known arguments."""
    svc, conv, graph, saver, llm, adapter, _ = _build(
        classify_plans=[_route_transfer()],
        op_plans=[{
            "action": "clarify", "tool_name": "prepare_transfer",
            "arguments": {"amount": "200"},
            "clarification_question":
                "Quel compte source et quel bénéficiaire ?",
        }],
    )
    out = _send(svc, conv, "Je souhaite effectuer un virement de 200 TND.")
    assert out.workflow_status == "AWAITING_CLARIFICATION"
    pending = _state(graph, saver, conv)["pending_operation"]
    assert pending["tool_name"] == "prepare_transfer"
    assert pending["collected_args"]["amount"] == "200"
    assert pending["intent"] == "TRANSFER_PREPARE"
    assert "virement de 200 TND" in pending["original_request"]


def test_clarify_without_tool_name_keeps_pending_tool_null():
    """B) Bare clarify → tool_name None; merge still possible later."""
    svc, conv, graph, saver, llm, adapter, _ = _build(
        classify_plans=[_route_transfer()],
        op_plans=[{
            "action": "clarify",
            "clarification_question": "Que souhaitez-vous faire ?",
        }],
    )
    _send(svc, conv, "virement")
    pending = _state(graph, saver, conv)["pending_operation"]
    assert pending["tool_name"] is None
    # A pending without a concrete tool still merges collected args once
    # a tool is planned (unit-level guarantee below).
    state = {"pending_operation": {
        "tool_name": None,
        "collected_args": {"amount": "200"}}}
    merged = _merge_pending_args(
        state, "prepare_transfer",
        {"source_account_id": "ACC", "beneficiary_id": "Ben"})
    assert merged == {
        "amount": "200", "source_account_id": "ACC",
        "beneficiary_id": "Ben"}


def test_route_same_agent_null_intent_preserves_pending():
    """C) Classifier route→banking_operations intent=null keeps pending."""
    svc, conv, graph, saver, llm, adapter, _ = _build(
        classify_plans=[
            _route_transfer(),
            {"action": "route", "target_agent": "banking_operations",
             "intent": None},
        ],
        op_plans=[
            {"action": "clarify", "tool_name": "prepare_transfer",
             "clarification_question": "Source et bénéficiaire ?"},
            {"action": "clarify", "tool_name": "prepare_transfer",
             "clarification_question": "Montant ?"},
        ],
    )
    _send(svc, conv, "virement de 200 TND")
    out = _send(svc, conv, "mon compte et Sami")
    assert out.workflow_status == "AWAITING_CLARIFICATION"
    assert out.detected_intent == "TRANSFER_PREPARE"  # preserved!
    pending = _state(graph, saver, conv)["pending_operation"]
    assert pending["intent"] == "TRANSFER_PREPARE"
    assert pending["tool_name"] == "prepare_transfer"


def test_route_same_agent_general_intent_preserves_pending():
    """D) intent=GENERAL is unasserted → pending TRANSFER_PREPARE kept."""
    svc, conv, graph, saver, llm, adapter, _ = _build(
        classify_plans=[
            _route_transfer(),
            {"action": "route", "target_agent": "banking_operations",
             "intent": "GENERAL"},
        ],
        op_plans=[
            {"action": "clarify", "tool_name": "prepare_transfer",
             "clarification_question": "Source et bénéficiaire ?"},
            {"action": "clarify", "tool_name": "prepare_transfer",
             "clarification_question": "Montant ?"},
        ],
    )
    _send(svc, conv, "virement de 200 TND")
    out = _send(svc, conv, "suite")
    assert out.detected_intent == "TRANSFER_PREPARE"
    pending = _state(graph, saver, conv)["pending_operation"]
    assert pending["intent"] == "TRANSFER_PREPARE"


def test_route_concrete_different_intent_clears_pending():
    """E) CARD_ACTION while TRANSFER pending → topic change → clear."""
    svc, conv, graph, saver, llm, adapter, _ = _build(
        classify_plans=[
            _route_transfer(),
            {"action": "route", "target_agent": "banking_operations",
             "intent": "CARD_ACTION"},
        ],
        op_plans=[
            {"action": "clarify", "tool_name": "prepare_transfer",
             "clarification_question": "Source et bénéficiaire ?"},
            {"action": "decline", "response": "card topic instead"},
        ],
    )
    _send(svc, conv, "virement de 200 TND")
    _send(svc, conv, "en fait bloque ma carte 4242")
    state = _state(graph, saver, conv)
    assert state.get("pending_operation") is None


def test_merge_retains_all_arguments_and_revalidates():
    """F+G) collected amount + fresh refs merge; resolution re-runs."""
    svc, conv, graph, saver, llm, adapter, _ = _build(
        classify_plans=[
            _route_transfer(),
            _route_transfer(),
        ],
        op_plans=[
            # Turn 1: clarify carrying the known amount (realistic Groq).
            {"action": "clarify", "tool_name": "prepare_transfer",
             "arguments": {"amount": "200"},
             "clarification_question": "Source et bénéficiaire ?"},
            # Turn 2: supplies the two missing references only.
            {"action": "tool_call", "tool_name": "prepare_transfer",
             "arguments": {
                 "source_account_id": "TN-E2E-CHK-001",
                 "beneficiary_id": "Sami Ben Ali"}},
        ],
    )
    _send(svc, conv, "Je souhaite effectuer un virement de 200 TND.")
    out = _send(svc, conv,
                "compte TN-E2E-CHK-001 vers Sami Ben Ali")
    assert out.workflow_status == "COMPLETED"
    prepares = [c for c in adapter.calls if c[0] == "prepare_transfer"]
    assert len(prepares) == 1
    args = prepares[0][1]
    # All three parameters present — amount came from collected_args.
    assert args["amount"] == "200"
    assert args["source_account_id"] == ACC_UUID
    assert args["beneficiary_id"] == BEN_UUID
