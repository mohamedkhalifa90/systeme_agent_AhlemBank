"""Phase 7.3 unit tests — ConversationChatService & Coordinator integration.

Fake repositories + fake compiled graph + fake async checkpointer factory.
No live DB, no LLM, no MCP, no credentials.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app.core.model_registry  # noqa: F401

from app.agents.auth import (
    AgentAuthContext,
    get_agent_auth_context,
)
from app.agents.state import AgentIntent, WorkflowStatus
from app.core.exceptions import NotFoundError, UnauthorizedError
from app.memory.short_term.chat_service import ConversationChatService
from app.memory.short_term.models import Conversation, Message, MessageRole
from app.memory.short_term.service import message_from_turn

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
CUST_A = uuid.uuid4()
CUST_B = uuid.uuid4()
USER_ID = uuid.uuid4()
TOKEN = "test-access-token"


def _ctx(customer_id=CUST_A) -> AgentAuthContext:
    return AgentAuthContext(
        user_id=USER_ID,
        role="BANKING_CLIENT",
        access_token=TOKEN,
        customer_id=customer_id,
        pdi="PDI-TEST",
    )


# ---------- Fakes ----------


class _FakeDB:
    def flush(self):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass

    def refresh(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        if getattr(obj, "created_at", None) is None:
            obj.created_at = NOW
        if getattr(obj, "updated_at", None) is None:
            obj.updated_at = NOW


class _FakeConvRepo:
    def __init__(self):
        self.items: dict[uuid.UUID, Conversation] = {}

    def get_by_id_for_customer(self, conversation_id, customer_id):
        c = self.items.get(conversation_id)
        if c is not None and c.customer_id == customer_id:
            return c
        return None


class _FakeMsgRepo:
    def __init__(self):
        self.items: list[Message] = []

    def list_for_conversation(self, conversation_id, *, limit=None):
        msgs = [m for m in self.items
                if m.conversation_id == conversation_id]
        msgs.sort(key=lambda m: (m.created_at or NOW, str(m.id)))
        return msgs[:limit] if limit else msgs

    def add(self, message):
        self.items.append(message)
        return message


class _FakeSnapshot:
    def __init__(self, values):
        self.values = values


class _FakeGraph:
    """Minimal CompiledStateGraph stand-in: aget_state + ainvoke.

    After each ainvoke the returned state becomes the checkpointed
    snapshot — mirroring how LangGraph persists the merged state.
    """

    def __init__(self, results=None, error=None):
        self._results = list(results or [])
        self._error = error
        self._snapshot_values: dict = {}
        self.ainvoke_calls: list[dict] = []
        self.checkpointers = []

    async def aget_state(self, config):
        return _FakeSnapshot(dict(self._snapshot_values))

    async def ainvoke(self, state, config):
        # Prove the auth ContextVar is bound during invocation.
        bound_token = get_agent_auth_context().access_token
        self.ainvoke_calls.append(
            {"state": state, "config": config, "token": bound_token}
        )
        if self._error is not None:
            raise self._error
        result = (
            self._results.pop(0) if self._results else {}
        )
        self._snapshot_values = dict(result)
        return result


@asynccontextmanager
async def _fake_checkpointer():
    yield object()


def _service(graph, conv_repo=None, msg_repo=None):
    conv_repo = conv_repo or _FakeConvRepo()
    msg_repo = msg_repo or _FakeMsgRepo()
    svc = ConversationChatService(
        _FakeDB(),
        conv_repo,
        msg_repo,
        graph_factory=lambda cp: graph,
        checkpointer_factory=_fake_checkpointer,
    )
    return svc, conv_repo, msg_repo


def _conversation(customer_id=CUST_A):
    c = Conversation(
        id=uuid.uuid4(), customer_id=customer_id, title="Chat")
    c.created_at = NOW
    c.updated_at = NOW
    return c


def _completed(text="Voici vos comptes."):
    return {
        "workflow_status": WorkflowStatus.COMPLETED,
        "final_response": text,
        "detected_intent": AgentIntent.ACCOUNT_QUERY,
    }


def _run(coro):
    return asyncio.run(coro)


# ---------- Tests ----------


def test_completed_turn_persists_user_and_assistant():
    graph = _FakeGraph(results=[_completed()])
    svc, conv_repo, msg_repo = _service(graph)
    conv = _conversation()
    conv_repo.items[conv.id] = conv

    out = _run(svc.send_message(
        conversation_id=conv.id, customer_id=CUST_A,
        content="  Bonjour  ", agent_ctx=_ctx()))

    assert out.workflow_status == "COMPLETED"
    assert out.detected_intent == "ACCOUNT_QUERY"
    assert out.assistant_message.content == "Voici vos comptes."
    assert out.user_message.content == "Bonjour"  # stripped
    roles = [m.role for m in msg_repo.items]
    assert roles == [MessageRole.USER, MessageRole.ASSISTANT]
    # thread_id stable = conversation.id
    call = graph.ainvoke_calls[0]
    assert call["config"]["configurable"]["thread_id"] == str(conv.id)
    # exactly one new HumanMessage appended — no history re-injection
    msgs = call["state"]["messages"]
    assert len(msgs) == 1
    assert msgs[0].content == "Bonjour"
    assert call["state"]["user_request"] == "Bonjour"
    # ContextVar was bound during invoke with the request token
    assert call["token"] == TOKEN


def test_awaiting_clarification_then_multi_turn_composition():
    clarify = {
        "workflow_status": WorkflowStatus.AWAITING_CLARIFICATION,
        "final_response": "Which account do you mean?",
        "pending_clarification_question": "Which account do you mean?",
    }
    done = _completed("Checking balance: 1200 TND.")
    graph = _FakeGraph(results=[clarify, done])
    svc, conv_repo, msg_repo = _service(graph)
    conv = _conversation()
    conv_repo.items[conv.id] = conv

    # Turn 1 — clarify
    out1 = _run(svc.send_message(
        conversation_id=conv.id, customer_id=CUST_A,
        content="my balance", agent_ctx=_ctx()))
    assert out1.workflow_status == "AWAITING_CLARIFICATION"
    assert out1.clarification_question == "Which account do you mean?"
    assert out1.assistant_message.content == "Which account do you mean?"

    # Turn 2 — checkpoint holds the pending question; composed request
    out2 = _run(svc.send_message(
        conversation_id=conv.id, customer_id=CUST_A,
        content="the checking one", agent_ctx=_ctx()))
    assert out2.workflow_status == "COMPLETED"
    req = graph.ainvoke_calls[1]["state"]["user_request"]
    assert "Assistant asked: Which account do you mean?" in req
    assert "Customer reply: the checking one" in req
    # same thread across turns
    assert graph.ainvoke_calls[0]["config"] == graph.ainvoke_calls[1]["config"]
    # 4 messages persisted: U/A/U/A in order
    assert [m.role for m in msg_repo.items] == [
        MessageRole.USER, MessageRole.ASSISTANT,
        MessageRole.USER, MessageRole.ASSISTANT,
    ]


def test_failed_turn_persists_final_response_with_failed_status():
    failed = {
        "workflow_status": WorkflowStatus.FAILED,
        "final_response": "I'm sorry, I couldn't understand your request.",
        "error_info": {"code": "CLASSIFY_LLM_ERROR"},
    }
    graph = _FakeGraph(results=[failed])
    svc, conv_repo, msg_repo = _service(graph)
    conv = _conversation()
    conv_repo.items[conv.id] = conv

    out = _run(svc.send_message(
        conversation_id=conv.id, customer_id=CUST_A,
        content="??", agent_ctx=_ctx()))

    assert out.workflow_status == "FAILED"
    assert out.assistant_message.content.startswith("I'm sorry")
    assert [m.role for m in msg_repo.items] == [
        MessageRole.USER, MessageRole.ASSISTANT]


def test_failed_without_final_response_uses_explicit_fallback():
    graph = _FakeGraph(results=[
        {"workflow_status": WorkflowStatus.FAILED}])
    svc, conv_repo, _ = _service(graph)
    conv = _conversation()
    conv_repo.items[conv.id] = conv

    out = _run(svc.send_message(
        conversation_id=conv.id, customer_id=CUST_A,
        content="x", agent_ctx=_ctx()))
    assert "something went wrong" in out.assistant_message.content


def test_unexpected_exception_propagates_and_resets_context():
    graph = _FakeGraph(error=RuntimeError("boom"))
    svc, conv_repo, msg_repo = _service(graph)
    conv = _conversation()
    conv_repo.items[conv.id] = conv

    with pytest.raises(RuntimeError):
        _run(svc.send_message(
            conversation_id=conv.id, customer_id=CUST_A,
            content="hi", agent_ctx=_ctx()))

    # USER message committed before the failure — never lost
    assert [m.role for m in msg_repo.items] == [MessageRole.USER]
    # ContextVar cleaned up even on exception
    with pytest.raises(UnauthorizedError):
        get_agent_auth_context()


def test_foreign_conversation_404_and_nothing_persisted():
    graph = _FakeGraph(results=[_completed()])
    svc, conv_repo, msg_repo = _service(graph)
    conv = _conversation(customer_id=CUST_B)
    conv_repo.items[conv.id] = conv

    with pytest.raises(NotFoundError):
        _run(svc.send_message(
            conversation_id=conv.id, customer_id=CUST_A,
            content="hi", agent_ctx=_ctx()))
    assert msg_repo.items == []
    assert graph.ainvoke_calls == []


def test_blank_content_rejected_before_graph():
    graph = _FakeGraph(results=[_completed()])
    svc, conv_repo, msg_repo = _service(graph)
    conv = _conversation()
    conv_repo.items[conv.id] = conv

    with pytest.raises(Exception):
        _run(svc.send_message(
            conversation_id=conv.id, customer_id=CUST_A,
            content="   ", agent_ctx=_ctx()))
    assert msg_repo.items == []
    assert graph.ainvoke_calls == []
