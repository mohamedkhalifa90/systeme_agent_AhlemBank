"""Phase 6.4 unit tests — Account Intelligence Agent.

Fakes for Groq LLM and MCP client; no live APIs, DB, or credentials.
"""

from __future__ import annotations

import asyncio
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
from app.agents.account_intelligence.tools import (
    TOOL_ARG_SPECS,
    MissingToolArguments,
    validate_tool_call,
)
from app.agents.auth import (
    AgentAuthContext,
    reset_agent_auth_context,
    set_agent_auth_context,
)
from app.agents.llm import LLMResponseError, LLMUnavailableError
from app.agents.mcp_adapter import AgentMcpToolAdapter
from app.agents.mcp_tools import READ_ONLY_TOOL_NAMES, WRITE_TOOL_NAMES
from app.agents.state import WorkflowStatus, assert_state_safe
from app.core.exceptions import (
    ForbiddenError,
    UnauthorizedError,
    ValidationError,
)
from app.mcp.client import McpAuthError, McpToolError, McpUnavailableError

ACC_ID = str(uuid.uuid4())
TXN_ID = str(uuid.uuid4())
TOKEN_A = "ai-token-AAAA"
TOKEN_B = "ai-token-BBBB"


# ---------- Fakes ----------


class FakeLLM:
    """Returns a canned plan for complete_json and canned text for complete."""

    def __init__(self, plan=None, answer="Synthesized answer.",
                 plan_error=None, synth_error=None):
        self.plan = plan if plan is not None else {
            "action": "tool_call",
            "tool_name": "get_accounts",
            "arguments": {},
            "intent": "accounts",
        }
        self.answer = answer
        self.plan_error = plan_error
        self.synth_error = synth_error
        self.json_calls: list[str] = []
        self.text_calls: list[str] = []

    async def complete_json(self, *, system, user, max_tokens=1024):
        self.json_calls.append(user)
        if self.plan_error:
            raise self.plan_error
        return dict(self.plan)

    async def complete(self, *, system, user, json_mode=False, max_tokens=1024):
        self.text_calls.append(user)
        if self.synth_error:
            raise self.synth_error
        return self.answer


class FakeMcpClient:
    """Routes canned payloads per tool name; records token+args per call."""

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
            {"is_error": False, "content": [{"type": "text", "text": "ok"}],
             "structured": {"items": []}, "request_id": "fake"},
        )


def _ctx(token=TOKEN_A, *, customer=True):
    return AgentAuthContext(
        user_id=uuid.uuid4(),
        role="BANKING_CLIENT" if customer else "BANKING_ADMIN",
        access_token=token,
        customer_id=uuid.uuid4() if customer else None,
        pdi="PDI" if customer else None,
    )


def _agent(plan=None, payloads=None, mcp_error=None, answer="Answer.",
           plan_error=None, synth_error=None):
    client = FakeMcpClient(payloads=payloads, error=mcp_error)
    adapter = AgentMcpToolAdapter(client)
    llm = FakeLLM(plan=plan, answer=answer, plan_error=plan_error,
                  synth_error=synth_error)
    return AccountIntelligenceAgent(llm, adapter), client, llm


def _run(agent, request="hello", ctx=None):
    async def main():
        cv = set_agent_auth_context(ctx or _ctx())
        try:
            return await agent.run({"user_request": request})
        finally:
            reset_agent_auth_context(cv)

    return asyncio.run(main())


def _plan(tool, args=None, action="tool_call"):
    return {"action": action, "tool_name": tool, "arguments": args or {},
            "intent": "test"}


BALANCE_PAYLOAD = {
    "is_error": False,
    "content": [{"type": "text", "text": "balance ok"}],
    "structured": {"account_id": ACC_ID, "balance": "1250.50",
                   "currency": "TND"},
    "request_id": "r1",
}
TXNS_PAYLOAD = {
    "is_error": False,
    "content": [{"type": "text", "text": "txns"}],
    "structured": {"items": [{"id": TXN_ID, "amount": "10.00",
                              "currency": "TND"}],
                   "total": 42, "page": 1, "page_size": 20,
                   "total_pages": 3},
    "request_id": "r2",
}


# ---------- A. Intent understanding ----------


def test_balance_request_uses_balance_tool():
    agent, client, _ = _agent(
        plan=_plan("get_account_balance", {"account_id": ACC_ID}),
        payloads={"get_account_balance": BALANCE_PAYLOAD})
    out = _run(agent, "what is my balance?")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls[0]["name"] == "get_account_balance"
    assert client.calls[0]["arguments"] == {"account_id": ACC_ID}
    assert out["final_response"] == "Answer."


def test_transaction_history_request():
    agent, client, _ = _agent(
        plan=_plan("get_transactions",
                   {"transaction_type": "transfer", "page": 1}),
        payloads={"get_transactions": TXNS_PAYLOAD})
    out = _run(agent, "show my transactions")
    assert client.calls[0]["name"] == "get_transactions"
    # enum coerced to backend value, page int preserved
    assert client.calls[0]["arguments"]["transaction_type"] == "TRANSFER"
    assert client.calls[0]["arguments"]["page"] == 1
    # partial pagination flagged for the synthesizer
    assert "PARTIAL RESULTS" in agent._llm.text_calls[0]


def test_transaction_detail_request():
    agent, client, _ = _agent(
        plan=_plan("get_transaction_details", {"transaction_id": TXN_ID}))
    _run(agent, "details of transaction X")
    assert client.calls[0]["name"] == "get_transaction_details"


def test_beneficiary_request():
    agent, client, _ = _agent(plan=_plan("get_beneficiaries"))
    _run(agent, "list my beneficiaries")
    assert client.calls[0]["name"] == "get_beneficiaries"
    assert client.calls[0]["arguments"] == {}


def test_transfer_status_request():
    agent, client, _ = _agent(plan=_plan("get_transfers", {"status": "executed"}))
    _run(agent, "status of my transfers")
    assert client.calls[0]["name"] == "get_transfers"
    assert client.calls[0]["arguments"]["status"] == "EXECUTED"


def test_card_status_request():
    agent, client, _ = _agent(plan=_plan("get_cards"))
    _run(agent, "what cards do I have?")
    assert client.calls[0]["name"] == "get_cards"


def test_dispute_status_request():
    agent, client, _ = _agent(plan=_plan("get_disputes"))
    _run(agent, "any disputes?")
    assert client.calls[0]["name"] == "get_disputes"


def test_unsupported_request_declined():
    agent, client, _ = _agent(
        plan={"action": "decline",
              "response": "I can only answer read-only questions."})
    out = _run(agent, "block my card")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls == []
    assert "read-only" in out["final_response"]


def test_clarify_action_asks_question():
    agent, client, _ = _agent(
        plan={"action": "clarify",
              "clarification_question": "Which account do you mean?"})
    out = _run(agent, "my balance")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert out["pending_clarification_question"] == "Which account do you mean?"
    assert client.calls == []


# ---------- B. Tool selection / restrictions ----------


def test_write_tool_rejected_by_validation():
    agent, client, _ = _agent(plan=_plan("create_beneficiary", {}))
    out = _run(agent, "add beneficiary")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []  # never reached MCP


def test_prepare_transfer_rejected():
    agent, client, _ = _agent(plan=_plan("prepare_transfer", {}))
    out = _run(agent, "send money")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


def test_unknown_tool_rejected():
    agent, client, _ = _agent(plan=_plan("delete_everything"))
    out = _run(agent, "do something")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


def test_all_catalog_tools_have_arg_specs():
    assert set(TOOL_ARG_SPECS) == READ_ONLY_TOOL_NAMES
    assert not (set(TOOL_ARG_SPECS) & WRITE_TOOL_NAMES)


# ---------- C. Authentication ----------


def test_missing_auth_context_fails_closed():
    agent, _, _ = _agent()
    with pytest.raises(UnauthorizedError):
        asyncio.run(agent.run({"user_request": "hi"}))


def test_admin_context_rejected():
    agent, client, _ = _agent()
    with pytest.raises(ForbiddenError):
        _run(agent, ctx=_ctx(customer=False))
    assert client.calls == []


def test_correct_token_reaches_mcp():
    agent, client, _ = _agent()
    _run(agent, ctx=_ctx(TOKEN_B))
    assert client.calls[0]["token"] == TOKEN_B


def test_concurrent_requests_isolated():
    agent, client, _ = _agent()

    async def one(token):
        cv = set_agent_auth_context(_ctx(token))
        try:
            return await agent.run({"user_request": "accounts"})
        finally:
            reset_agent_auth_context(cv)

    async def main():
        await asyncio.gather(one(TOKEN_A), one(TOKEN_B))

    asyncio.run(main())
    tokens = sorted(c["token"] for c in client.calls)
    assert tokens == sorted([TOKEN_A, TOKEN_B])


def test_identity_args_rejected_before_network():
    agent, client, _ = _agent(
        plan=_plan("get_accounts", {"customer_id": str(uuid.uuid4())}))
    out = _run(agent, "my accounts")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


# ---------- D. Tool arguments ----------


def test_missing_required_arg_triggers_clarification():
    agent, client, _ = _agent(
        plan=_plan("get_account_balance", {}))  # account_id missing
    out = _run(agent, "what is the balance?")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "account" in out["pending_clarification_question"].lower()
    assert client.calls == []


def test_unsupported_filter_rejected():
    agent, client, _ = _agent(
        plan=_plan("get_transactions", {"merchant_name": "Carrefour"}))
    out = _run(agent, "carrefour transactions")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


def test_unresolvable_account_reference_clarifies():
    """A non-UUID account_id is treated as a possible public account
    number: the agent looks it up via get_accounts and clarifies when
    nothing matches, instead of failing validation outright."""
    agent, client, _ = _agent(
        plan=_plan("get_account_details", {"account_id": "not-a-uuid"}))
    out = _run(agent, "account details")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert [c["name"] for c in client.calls] == ["get_accounts"]


def test_invalid_enum_rejected():
    agent, client, _ = _agent(
        plan=_plan("get_transfers", {"status": "banana"}))
    out = _run(agent, "transfers")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


def test_page_size_bounds_enforced():
    with pytest.raises(ValidationError):
        validate_tool_call("get_transactions", {"page_size": 500})
    with pytest.raises(ValidationError):
        validate_tool_call("get_transactions", {"page": 0})


def test_missing_tool_arguments_exception():
    with pytest.raises(MissingToolArguments) as ei:
        validate_tool_call("get_card_details", {})
    assert ei.value.missing == ["card_id"]


# ---------- E. Financial accuracy / state ----------


def test_mcp_results_preserved_in_state():
    agent, _, _ = _agent(
        plan=_plan("get_account_balance", {"account_id": ACC_ID}),
        payloads={"get_account_balance": BALANCE_PAYLOAD})
    out = _run(agent, "balance?")
    tr = out["tool_results"][0]
    assert tr.raw["structured"]["balance"] == "1250.50"
    assert tr.raw["structured"]["currency"] == "TND"
    assert_state_safe(tr.model_dump(mode="json"))


def test_empty_results_not_treated_as_zero():
    empty = {"is_error": False,
             "content": [{"type": "text", "text": "none"}],
             "structured": {"items": [], "total": 0}, "request_id": "e"}
    agent, _, llm = _agent(
        plan=_plan("get_beneficiaries"),
        payloads={"get_beneficiaries": empty},
        answer="You have no beneficiaries registered.")
    out = _run(agent, "beneficiaries?")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert out["tool_results"][0].raw["structured"]["items"] == []
    # synthesis prompt carried the raw empty payload, not a fabricated zero
    assert '"items": []' in llm.text_calls[0]


def test_no_financial_data_in_state_or_token():
    agent, client, _ = _agent()
    out = _run(agent, ctx=_ctx(TOKEN_A))
    import json as _json
    blob = _json.dumps(out, default=str)
    assert TOKEN_A not in blob
    assert_state_safe({k: v for k, v in out.items()})


def test_sensitive_workflow_fields_untouched():
    agent, _, _ = _agent()
    out = _run(agent, "accounts")
    assert "pending_transfer_snapshot" not in out
    assert "pending_transfer_id" not in out


# ---------- F. Error handling ----------


def test_groq_unavailable_fails_safely():
    agent, client, _ = _agent(plan_error=LLMUnavailableError("down"))
    out = _run(agent, "balance?")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []
    assert "couldn't complete" in out["final_response"]


def test_groq_bad_plan_response():
    agent, _, _ = _agent(plan_error=LLMResponseError("bad json"))
    out = _run(agent, "balance?")
    assert out["workflow_status"] == WorkflowStatus.FAILED


def test_mcp_unavailable_fails_safely():
    agent, _, _ = _agent(mcp_error=McpUnavailableError("down"))
    out = _run(agent, "accounts")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert "couldn't complete" in out["final_response"]


def test_mcp_auth_error_fails_safely():
    agent, _, _ = _agent(mcp_error=McpAuthError("expired"))
    out = _run(agent, "accounts")
    assert out["workflow_status"] == WorkflowStatus.FAILED


def test_mcp_tool_error_fails_safely():
    agent, _, _ = _agent(mcp_error=McpToolError("protocol"))
    out = _run(agent, "accounts")
    assert out["workflow_status"] == WorkflowStatus.FAILED


def test_tool_level_error_reported():
    err_payload = {"is_error": True,
                   "content": [{"type": "text", "text": "Not found."}],
                   "structured": None, "request_id": "x"}
    agent, _, _ = _agent(
        plan=_plan("get_account_details", {"account_id": ACC_ID}),
        payloads={"get_account_details": err_payload})
    out = _run(agent, "account details")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert out["tool_results"][0].is_error is True
    assert "Not found" in out["final_response"]


def test_synth_llm_failure_still_completes_honestly():
    agent, _, _ = _agent(synth_error=LLMUnavailableError("down"))
    out = _run(agent, "accounts")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert "couldn't compose" in out["final_response"]
    assert out["tool_results"]  # real data was retrieved


def test_empty_user_request_asks_clarification():
    agent, client, _ = _agent()
    out = _run(agent, "   ")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert client.calls == []


# ---------- Graph integration ----------


def test_subgraph_executes_end_to_end():
    agent, client, _ = _agent()

    async def main():
        cv = set_agent_auth_context(_ctx())
        try:
            graph = build_account_intelligence_graph(agent=agent)
            return await graph.ainvoke(
                {"user_request": "my accounts"},
                config={"configurable": {"thread_id": f"g-{uuid.uuid4()}"}},
            )
        finally:
            reset_agent_auth_context(cv)

    out = asyncio.run(main())
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls[0]["name"] == "get_accounts"


# ---------- Plan-prompt routing regression (post-E2E clarify bug) ----------


def test_plan_prompt_routes_general_account_requests_to_get_accounts():
    """The planner must map plural/general account questions to the
    zero-argument get_accounts tool instead of asking for account_id."""
    from app.agents.account_intelligence.prompts import PLAN_SYSTEM

    assert "get_accounts" in PLAN_SYSTEM
    assert "NO arguments" in PLAN_SYSTEM
    # Catalog line for the zero-arg tool is advertised to the planner.
    assert "get_accounts(no arguments)" in PLAN_SYSTEM
    # Explicit guard against the observed failure mode.
    assert "Do NOT ask for an account_id" in PLAN_SYSTEM


def test_validate_tool_call_accepts_empty_arguments_for_get_accounts():
    """Deterministic layer must accept the zero-arg plan the prompt now
    instructs the LLM to emit for general account requests."""
    for raw in (None, {}, {"arguments": {}}.get("arguments")):
        assert validate_tool_call("get_accounts", raw) == {}


# ---------- Public account-number resolution ----------

ACCOUNTS_PAYLOAD = {
    "is_error": False,
    "content": [{"type": "text", "text": "accounts"}],
    "structured": {
        "items": [
            {"id": ACC_ID, "account_number": "TN-E2E-CHK-001",
             "account_type": "CHECKING", "currency": "TND",
             "balance": "5000.00", "status": "ACTIVE"},
            {"id": str(uuid.uuid4()), "account_number": "TN-E2E-SAV-001",
             "account_type": "SAVINGS", "currency": "TND",
             "balance": "12000.00", "status": "ACTIVE"},
        ],
        "total": 2,
    },
    "request_id": "r3",
}


def _balance_by_number_plan():
    return _plan("get_account_balance",
                 {"account_id": "tn-e2e-chk-001"})  # case-insensitive


def test_account_number_resolves_to_uuid_and_completes():
    agent, client, _ = _agent(
        plan=_balance_by_number_plan(),
        payloads={"get_accounts": ACCOUNTS_PAYLOAD,
                  "get_account_balance": BALANCE_PAYLOAD})
    out = _run(agent, "quel est le solde de TN-E2E-CHK-001 ?")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    names = [c["name"] for c in client.calls]
    assert names == ["get_accounts", "get_account_balance"]
    assert client.calls[1]["arguments"] == {"account_id": ACC_ID}
    # lookup ToolResult is merged into state for transparency
    assert [t.tool_name for t in out["tool_results"]] == [
        "get_accounts", "get_account_balance"]


def test_account_number_resolution_precedes_detail_call():
    agent, client, _ = _agent(
        plan=_balance_by_number_plan(),
        payloads={"get_accounts": ACCOUNTS_PAYLOAD,
                  "get_account_balance": BALANCE_PAYLOAD})
    _run(agent, "balance of TN-E2E-CHK-001")
    assert client.calls[0]["name"] == "get_accounts"
    assert client.calls[0]["arguments"] == {}
    assert client.calls[1]["name"] == "get_account_balance"


def test_unknown_account_number_asks_clarification():
    agent, client, _ = _agent(
        plan=_plan("get_account_balance",
                   {"account_id": "TN-E2E-NOPE-999"}),
        payloads={"get_accounts": ACCOUNTS_PAYLOAD})
    out = _run(agent, "balance of TN-E2E-NOPE-999")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "TN-E2E-NOPE-999" in out["final_response"]
    assert [c["name"] for c in client.calls] == ["get_accounts"]


def test_ambiguous_account_reference_fails_closed():
    dup = {"id": str(uuid.uuid4()), "account_number": "TN-E2E-CHK-001"}
    payload = {"is_error": False, "content": [],
               "structured": {"items": [
                   {"id": ACC_ID, "account_number": "TN-E2E-CHK-001"},
                   dup], "total": 2}}
    agent, client, _ = _agent(
        plan=_plan("get_account_balance",
                   {"account_id": "TN-E2E-CHK-001"}),
        payloads={"get_accounts": payload})
    out = _run(agent, "balance of TN-E2E-CHK-001")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "More than one" in out["final_response"]
    assert [c["name"] for c in client.calls] == ["get_accounts"]


def test_valid_uuid_skips_resolution():
    agent, client, _ = _agent(
        plan=_plan("get_account_balance", {"account_id": ACC_ID}),
        payloads={"get_account_balance": BALANCE_PAYLOAD})
    out = _run(agent, "balance of account " + ACC_ID)
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert [c["name"] for c in client.calls] == ["get_account_balance"]
    assert client.calls[0]["arguments"] == {"account_id": ACC_ID}


def test_account_details_also_resolves_account_number():
    agent, client, _ = _agent(
        plan=_plan("get_account_details",
                   {"account_id": "TN-E2E-CHK-001"}),
        payloads={"get_accounts": ACCOUNTS_PAYLOAD})
    out = _run(agent, "details of TN-E2E-CHK-001")
    names = [c["name"] for c in client.calls]
    assert names == ["get_accounts", "get_account_details"]
    assert client.calls[1]["arguments"] == {"account_id": ACC_ID}


# ---------- Transfer reference resolution (deictic/ordinal) ----------

TRF_ID = str(uuid.uuid4())
TRF_ID_2 = str(uuid.uuid4())
TRF_DETAIL_PAYLOAD = {
    "is_error": False,
    "content": [{"type": "text", "text": "transfer detail"}],
    "structured": {"id": TRF_ID, "status": "PENDING_CLIENT_CONFIRMATION",
                   "amount": "200.00", "currency": "TND"},
    "request_id": "td1",
}


def _trf_item(tid, status="PENDING_CLIENT_CONFIRMATION", ts="2026-12-26T00:00:00+00:00"):
    return {"id": tid, "status": status, "amount": "200.00",
            "currency": "TND", "created_at": ts}


def _transfers_payload(items):
    return {
        "is_error": False,
        "content": [{"type": "text", "text": "transfers"}],
        "structured": {"items": items, "total": len(items),
                       "page": 1, "page_size": 20, "total_pages": 1},
        "request_id": "tl1",
    }


def test_latest_transfer_reference_resolves_to_uuid():
    agent, client, _ = _agent(
        plan=_plan("get_transfer_details",
                   {"transfer_id": "mon dernier virement"}),
        payloads={
            "get_transfers": _transfers_payload([
                _trf_item(TRF_ID, ts="2026-12-26T01:00:00+00:00"),
                _trf_item(TRF_ID_2, status="EXECUTED",
                          ts="2026-12-25T01:00:00+00:00"),
            ]),
            "get_transfer_details": TRF_DETAIL_PAYLOAD,
        })
    out = _run(agent, "quel est le statut de mon dernier virement ?")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    names = [c["name"] for c in client.calls]
    assert names == ["get_transfers", "get_transfer_details"]
    # newest-first ordering → first item wins deterministically
    assert client.calls[1]["arguments"] == {"transfer_id": TRF_ID}
    # lookup ToolResult merged for transparency
    assert [t.tool_name for t in out["tool_results"]] == [
        "get_transfers", "get_transfer_details"]


def test_pending_transfer_reference_filters_by_status():
    agent, client, _ = _agent(
        plan=_plan("get_transfer_details",
                   {"transfer_id": "mon virement en attente"}),
        payloads={
            "get_transfers": _transfers_payload([_trf_item(TRF_ID)]),
            "get_transfer_details": TRF_DETAIL_PAYLOAD,
        })
    out = _run(agent,
               "où en est mon virement en attente de confirmation ?")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls[0]["name"] == "get_transfers"
    assert client.calls[0]["arguments"] == {
        "status": "PENDING_CLIENT_CONFIRMATION"}
    assert client.calls[1]["arguments"] == {"transfer_id": TRF_ID}


def test_single_pending_transfer_resolves_without_latest_wording():
    agent, client, _ = _agent(
        plan=_plan("get_transfer_details",
                   {"transfer_id": "le virement en attente"}),
        payloads={
            "get_transfers": _transfers_payload([_trf_item(TRF_ID)]),
            "get_transfer_details": TRF_DETAIL_PAYLOAD,
        })
    out = _run(agent, "statut du virement en attente de confirmation")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls[1]["arguments"] == {"transfer_id": TRF_ID}


def test_multiple_pending_transfers_without_latest_clarifies():
    agent, client, _ = _agent(
        plan=_plan("get_transfer_details",
                   {"transfer_id": "mon virement en attente"}),
        payloads={
            "get_transfers": _transfers_payload([
                _trf_item(TRF_ID), _trf_item(TRF_ID_2),
            ]),
        })
    out = _run(agent, "mon virement en attente de confirmation")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "several transfers" in out["final_response"]
    assert [c["name"] for c in client.calls] == ["get_transfers"]


def test_latest_pending_transfer_resolves_among_several():
    agent, client, _ = _agent(
        plan=_plan("get_transfer_details",
                   {"transfer_id": "mon dernier virement en attente"}),
        payloads={
            "get_transfers": _transfers_payload([
                _trf_item(TRF_ID, ts="2026-12-26T02:00:00+00:00"),
                _trf_item(TRF_ID_2, ts="2026-12-26T01:00:00+00:00"),
            ]),
            "get_transfer_details": TRF_DETAIL_PAYLOAD,
        })
    out = _run(agent,
               "le statut de mon dernier virement en attente")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls[0]["arguments"] == {
        "status": "PENDING_CLIENT_CONFIRMATION"}
    assert client.calls[1]["arguments"] == {"transfer_id": TRF_ID}


def test_no_matching_transfer_clarifies():
    agent, client, _ = _agent(
        plan=_plan("get_transfer_details",
                   {"transfer_id": "mon dernier virement"}),
        payloads={"get_transfers": _transfers_payload([])})
    out = _run(agent, "statut de mon dernier virement")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "couldn't find a transfer" in out["final_response"]
    assert [c["name"] for c in client.calls] == ["get_transfers"]


def test_valid_transfer_uuid_skips_resolution():
    agent, client, _ = _agent(
        plan=_plan("get_transfer_details", {"transfer_id": TRF_ID}),
        payloads={"get_transfer_details": TRF_DETAIL_PAYLOAD})
    out = _run(agent, "details of transfer " + TRF_ID)
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert [c["name"] for c in client.calls] == ["get_transfer_details"]
    assert client.calls[0]["arguments"] == {"transfer_id": TRF_ID}


def test_transfer_lookup_error_fails_safely():
    payload = {"is_error": True,
               "content": [{"type": "text", "text": "boom"}],
               "structured": {}}
    agent, client, _ = _agent(
        plan=_plan("get_transfer_details",
                   {"transfer_id": "mon dernier virement"}),
        payloads={"get_transfers": payload})
    out = _run(agent, "statut de mon dernier virement")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert [c["name"] for c in client.calls] == ["get_transfers"]


def test_account_reference_resolution_unaffected():
    """Existing account-number resolution still runs before transfers."""
    agent, client, _ = _agent(
        plan=_plan("get_account_balance",
                   {"account_id": "TN-E2E-CHK-001"}),
        payloads={"get_accounts": ACCOUNTS_PAYLOAD,
                  "get_account_balance": BALANCE_PAYLOAD})
    out = _run(agent, "solde de TN-E2E-CHK-001")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert [c["name"] for c in client.calls] == [
        "get_accounts", "get_account_balance"]
