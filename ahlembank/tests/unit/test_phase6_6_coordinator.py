"""Phase 6.6 unit tests — Coordinator Agent & multi-agent orchestration.

Fakes for Groq LLM and MCP; specialist subgraphs tested both as injected
node callables and as real compiled subgraphs with fake agents.
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agents.account_intelligence.agent import AccountIntelligenceAgent
from app.agents.account_intelligence.nodes import (
    build_account_intelligence_graph,
)
from app.agents.auth import (
    AgentAuthContext,
    reset_agent_auth_context,
    set_agent_auth_context,
)
from app.agents.banking_operations.agent import BankingOperationsAgent
from app.agents.banking_operations.nodes import (
    build_banking_operations_graph,
)
from app.agents.coordinator.classifier import (
    ALLOWED_TARGETS,
    INTENT_AGENT,
    resolve_classification,
)
from app.agents.coordinator.nodes import (
    build_coordinator_graph,
    route_after_classify,
)
from app.agents.llm import LLMUnavailableError
from app.agents.mcp_adapter import AgentMcpToolAdapter
from app.agents.state import AgentIntent, WorkflowStatus, assert_state_safe
from app.mcp.client import McpUnavailableError

TOKEN_A = "coord-token-AAAA"
TOKEN_B = "coord-token-BBBB"


# ---------- Fakes ----------


class FakeLLM:
    def __init__(self, plan=None, answer="ok", error=None):
        self.plan = plan if plan is not None else {"action": "clarify"}
        self.answer = answer
        self.error = error
        self.calls = 0

    async def complete_json(self, *, system, user, max_tokens=1024):
        self.calls += 1
        if self.error:
            raise self.error
        return dict(self.plan)

    async def complete(self, *, system, user, json_mode=False,
                       max_tokens=1024):
        return self.answer


class FakeMcpClient:
    def __init__(self, payloads=None, error=None):
        self.payloads = payloads or {}
        self.error = error
        self.calls: list[dict] = []

    async def call_tool(self, *, access_token, name, arguments=None):
        self.calls.append({"token": access_token, "name": name,
                           "arguments": arguments})
        if self.error:
            raise self.error
        return self.payloads.get(
            name,
            {"is_error": False,
             "content": [{"type": "text", "text": "ok"}],
             "structured": {"items": []}, "request_id": "f"})


def _ctx(token=TOKEN_A, *, customer=True):
    return AgentAuthContext(
        user_id=uuid.uuid4(),
        role="BANKING_CLIENT" if customer else "BANKING_ADMIN",
        access_token=token,
        customer_id=uuid.uuid4() if customer else None,
        pdi="PDI" if customer else None)


def _specialist_fakes(ai_tool="get_accounts", ops_tool="get_accounts"):
    """Real specialist agents backed by fakes."""
    ai_client = FakeMcpClient()
    ops_client = FakeMcpClient()
    ai = AccountIntelligenceAgent(
        FakeLLM(plan={"action": "tool_call", "tool_name": ai_tool,
                      "arguments": {}}),
        AgentMcpToolAdapter(ai_client))
    ops = BankingOperationsAgent(
        FakeLLM(plan={"action": "tool_call", "tool_name": ops_tool,
                      "arguments": {"transfer_id": str(uuid.uuid4())}
                      if ops_tool != "get_accounts" else {}}),
        AgentMcpToolAdapter(ops_client))
    return ai, ops, ai_client, ops_client


def _graph(coord_plan, ai=None, ops=None, coord_error=None):
    llm = FakeLLM(plan=coord_plan, error=coord_error)
    ai_g = ai if ai is not None else _recorder("ai")
    ops_g = ops if ops is not None else _recorder("ops")
    return build_coordinator_graph(llm=llm, account_intelligence=ai_g,
                                   banking_operations=ops_g), llm


def _recorder(tag):
    calls = []

    async def node(state):
        calls.append(state.get("user_request"))
        return {"final_response": f"{tag}-handled",
                "workflow_status": WorkflowStatus.COMPLETED,
                "selected_agent": tag}

    node.calls = calls
    return node


def _run(graph, request="hi", ctx=None):
    async def main():
        cv = set_agent_auth_context(ctx or _ctx())
        try:
            return await graph.ainvoke(
                {"user_request": request},
                config={"configurable": {"thread_id": f"c-{uuid.uuid4()}"}})
        finally:
            reset_agent_auth_context(cv)
    return asyncio.run(main())


# ---------- A. Classification unit tests ----------


def test_resolve_route_to_ai():
    cls = resolve_classification({
        "action": "route", "intent": "ACCOUNT_QUERY",
        "target_agent": "account_intelligence"})
    assert cls.kind == "route"
    assert cls.target_agent == "account_intelligence"
    assert cls.intent == AgentIntent.ACCOUNT_QUERY


def test_resolve_route_to_ops():
    cls = resolve_classification({
        "action": "route", "intent": "TRANSFER_PREPARE",
        "target_agent": "banking_operations"})
    assert cls.target_agent == "banking_operations"


def test_resolve_clarify():
    cls = resolve_classification({
        "action": "clarify", "clarification_question": "Which one?"})
    assert cls.kind == "clarify" and cls.question == "Which one?"


def test_resolve_unsupported():
    cls = resolve_classification({"action": "unsupported",
                                  "response": "Can't do that."})
    assert cls.kind == "unsupported" and "Can't" in cls.response


def test_invalid_action_fails():
    assert resolve_classification({"action": "hack"}).kind == "failed"
    assert resolve_classification("not-a-dict").kind == "failed"
    assert resolve_classification({}).kind == "failed"


def test_invalid_intent_rejected():
    cls = resolve_classification({
        "action": "route", "intent": "DESTROY_BANK",
        "target_agent": "account_intelligence"})
    assert cls.kind == "failed"


def test_invalid_target_falls_back_to_intent():
    cls = resolve_classification({
        "action": "route", "intent": "CARD_ACTION",
        "target_agent": "admin_panel"})
    assert cls.kind == "route"
    assert cls.target_agent == "banking_operations"


def test_ambiguous_intent_without_target_clarifies():
    cls = resolve_classification({
        "action": "route", "intent": "BENEFICIARY_MANAGE",
        "target_agent": None})
    assert cls.kind == "clarify"


def test_only_two_targets_allowed():
    assert ALLOWED_TARGETS == {"account_intelligence", "banking_operations"}


# ---------- B. Graph-level routing ----------


def test_account_request_routes_to_ai():
    g, _ = _graph({"action": "route", "intent": "ACCOUNT_QUERY",
                   "target_agent": "account_intelligence"})
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "route", "intent": "ACCOUNT_QUERY",
                   "target_agent": "account_intelligence"},
                  ai=ai, ops=ops)
    out = _run(g, "what is my balance?")
    assert out["selected_agent"] == "ai" or ai.calls
    assert ai.calls and not ops.calls
    assert out["workflow_status"] == WorkflowStatus.COMPLETED


def test_transfer_request_routes_to_ops():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "route", "intent": "TRANSFER_PREPARE",
                   "target_agent": "banking_operations"},
                  ai=ai, ops=ops)
    out = _run(g, "transfer 100 to Ali")
    assert ops.calls and not ai.calls
    assert out["final_response"] == "ops-handled"


def test_card_action_routes_to_ops():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "route", "intent": "CARD_ACTION",
                   "target_agent": "banking_operations"},
                  ai=ai, ops=ops)
    _run(g, "block my card")
    assert ops.calls and not ai.calls


def test_dispute_create_routes_to_ops():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "route", "intent": "DISPUTE_CREATE",
                   "target_agent": "banking_operations"},
                  ai=ai, ops=ops)
    _run(g, "dispute this charge")
    assert ops.calls and not ai.calls


def test_transaction_query_routes_to_ai():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "route", "intent": "TRANSACTION_QUERY",
                   "target_agent": "account_intelligence"},
                  ai=ai, ops=ops)
    _run(g, "show transactions")
    assert ai.calls and not ops.calls


def test_ambiguous_produces_clarification():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "clarify",
                   "clarification_question": "View or act?"},
                  ai=ai, ops=ops)
    out = _run(g, "manage beneficiary")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert out["final_response"] == "View or act?"
    assert not ai.calls and not ops.calls


def test_unsupported_invokes_neither_agent():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "unsupported",
                   "response": "That's outside my scope."},
                  ai=ai, ops=ops)
    out = _run(g, "what's the weather?")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert "outside my scope" in out["final_response"]
    assert not ai.calls and not ops.calls


def test_invalid_classification_fails_safely():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "route", "intent": "HACK",
                   "target_agent": "account_intelligence"},
                  ai=ai, ops=ops)
    out = _run(g, "hack")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert not ai.calls and not ops.calls


def test_route_without_target_or_intent_clarifies():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "route"}, ai=ai, ops=ops)
    out = _run(g, "something vague")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert not ai.calls and not ops.calls


# ---------- C. Real subgraph integration ----------


def test_real_ai_subgraph_executes():
    coord = FakeLLM(plan={"action": "route", "intent": "ACCOUNT_QUERY",
                          "target_agent": "account_intelligence"})
    ai, ops, ai_client, ops_client = _specialist_fakes(ai_tool="get_accounts")
    g = build_coordinator_graph(
        llm=coord,
        account_intelligence=build_account_intelligence_graph(agent=ai),
        banking_operations=build_banking_operations_graph(agent=ops))
    out = _run(g, "show my accounts")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert ai_client.calls[0]["name"] == "get_accounts"
    assert ops_client.calls == []
    assert out["tool_results"][0].tool_name == "get_accounts"


def test_real_ops_subgraph_executes():
    coord = FakeLLM(plan={"action": "route", "intent": "TRANSFER_CANCEL",
                          "target_agent": "banking_operations"})
    ai, ops, ai_client, ops_client = _specialist_fakes(
        ops_tool="cancel_transfer")
    g = build_coordinator_graph(
        llm=coord,
        account_intelligence=build_account_intelligence_graph(agent=ai),
        banking_operations=build_banking_operations_graph(agent=ops))
    # cancel_transfer needs transfer_id arg — fake ops plan supplies it
    out = _run(g, "cancel transfer")
    assert ops_client.calls, "ops subgraph should have been invoked"
    assert ai_client.calls == []


def test_specialist_state_propagates():
    coord = FakeLLM(plan={"action": "route", "intent": "ACCOUNT_QUERY",
                          "target_agent": "account_intelligence"})
    ai, ops, _, _ = _specialist_fakes(ai_tool="get_accounts")
    g = build_coordinator_graph(
        llm=coord,
        account_intelligence=build_account_intelligence_graph(agent=ai),
        banking_operations=build_banking_operations_graph(agent=ops))
    out = _run(g, "accounts please")
    assert out["detected_intent"] == "ACCOUNT_QUERY"
    assert out["selected_agent"] == "account_intelligence"
    assert out["final_response"] == "ok"  # specialist synth answer


# ---------- D. Security ----------


def test_coordinator_has_no_mcp_access():
    """The coordinator module exposes no tool-invocation surface."""
    import app.agents.coordinator.nodes as cn
    assert not hasattr(cn, "call_tool")
    assert not hasattr(cn, "AgentMcpToolAdapter")


def test_llm_cannot_inject_identity_via_route():
    """Identity-shaped fields in classification are ignored entirely."""
    cls = resolve_classification({
        "action": "route", "intent": "ACCOUNT_QUERY",
        "target_agent": "account_intelligence",
        "customer_id": "evil", "user_id": "evil", "role": "ADMIN"})
    assert cls.kind == "route"
    # classification carries no identity at all
    assert not hasattr(cls, "customer_id")


def test_tokens_never_in_final_state():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "route", "intent": "ACCOUNT_QUERY",
                   "target_agent": "account_intelligence"},
                  ai=ai, ops=ops)
    out = _run(g, "balance?", ctx=_ctx(TOKEN_A))
    blob = json.dumps(out, default=str)
    assert TOKEN_A not in blob
    assert_state_safe({k: v for k, v in out.items() if v is not None})


def test_missing_auth_fails_closed():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "route"}, ai=ai, ops=ops)
    with pytest.raises(Exception):
        asyncio.run(g.ainvoke(
            {"user_request": "hi"},
            config={"configurable": {"thread_id": "noauth"}}))


def test_admin_rejected():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph({"action": "route"}, ai=ai, ops=ops)
    from app.core.exceptions import ForbiddenError
    with pytest.raises(ForbiddenError):
        _run(g, ctx=_ctx(customer=False))


def test_concurrent_isolation():
    seen = []

    async def spy(state):
        from app.agents.auth import get_agent_auth_context
        seen.append(get_agent_auth_context().access_token)
        return {"final_response": "done",
                "workflow_status": WorkflowStatus.COMPLETED}

    g, _ = _graph({"action": "route", "intent": "ACCOUNT_QUERY",
                   "target_agent": "account_intelligence"},
                  ai=spy, ops=_recorder("ops"))

    async def main():
        async def one(tok):
            cv = set_agent_auth_context(_ctx(tok))
            try:
                await g.ainvoke({"user_request": "x"},
                                config={"configurable":
                                        {"thread_id": f"i-{uuid.uuid4()}"}})
            finally:
                reset_agent_auth_context(cv)
        await asyncio.gather(one(TOKEN_A), one(TOKEN_B))

    asyncio.run(main())
    assert sorted(seen) == sorted([TOKEN_A, TOKEN_B])


# ---------- E. Error handling ----------


def test_classification_llm_failure():
    ai, ops = _recorder("ai"), _recorder("ops")
    g, _ = _graph(None, ai=ai, ops=ops,
                  coord_error=LLMUnavailableError("down"))
    out = _run(g, "hello")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert not ai.calls and not ops.calls
    assert "couldn't understand" in out["final_response"]


def test_specialist_failure_propagates_as_failed():
    async def failing(state):
        return {"workflow_status": WorkflowStatus.FAILED,
                "final_response": "Operation failed safely.",
                "error_info": {"code": "TOOL_ERROR"}}

    g, _ = _graph({"action": "route", "intent": "CARD_ACTION",
                   "target_agent": "banking_operations"},
                  ai=_recorder("ai"), ops=failing)
    out = _run(g, "block card")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert "failed safely" in out["final_response"].lower()


def test_mcp_unavailable_inside_specialist():
    coord = FakeLLM(plan={"action": "route", "intent": "ACCOUNT_QUERY",
                          "target_agent": "account_intelligence"})
    ai_client = FakeMcpClient(error=McpUnavailableError("down"))
    ai = AccountIntelligenceAgent(
        FakeLLM(plan={"action": "tool_call", "tool_name": "get_accounts",
                      "arguments": {}}),
        AgentMcpToolAdapter(ai_client))
    ops = BankingOperationsAgent(FakeLLM(plan={"action": "decline"}),
                                 AgentMcpToolAdapter(FakeMcpClient()))
    g = build_coordinator_graph(
        llm=coord,
        account_intelligence=build_account_intelligence_graph(agent=ai),
        banking_operations=build_banking_operations_graph(agent=ops))
    out = _run(g, "accounts")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert "couldn't" in out["final_response"].lower()


def test_router_safe_default():
    """route_after_classify never routes on unvalidated selections."""
    assert route_after_classify({"workflow_status":
                                 WorkflowStatus.IN_PROGRESS,
                                 "selected_agent": "root"}) == "end"
    assert route_after_classify({"workflow_status":
                                 WorkflowStatus.IN_PROGRESS,
                                 "selected_agent": None}) == "end"
    assert route_after_classify({"workflow_status":
                                 WorkflowStatus.COMPLETED}) == "end"


# ---------- F. Regression sanity ----------


def test_intent_agent_map_covers_unambiguous_intents():
    assert INTENT_AGENT[AgentIntent.ACCOUNT_QUERY] == "account_intelligence"
    assert INTENT_AGENT[AgentIntent.TRANSACTION_QUERY] == "account_intelligence"
    assert INTENT_AGENT[AgentIntent.CARD_ACTION] == "banking_operations"
    assert AgentIntent.BENEFICIARY_MANAGE not in INTENT_AGENT
