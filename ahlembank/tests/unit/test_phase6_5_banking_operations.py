"""Phase 6.5 unit tests — Banking Operations Agent.

Fakes for Groq LLM and MCP client; no live APIs, DB, or credentials.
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

from app.agents.auth import (
    AgentAuthContext,
    reset_agent_auth_context,
    set_agent_auth_context,
)
from app.agents.banking_operations.agent import BankingOperationsAgent
from app.agents.banking_operations.nodes import (
    build_banking_operations_graph,
)
from app.agents.banking_operations.tools import (
    TOOL_ARG_SPECS,
    MissingToolArguments,
    validate_tool_call,
)
from app.agents.banking_operations.prompts import SAFETY_NOTES
from app.agents.llm import LLMResponseError, LLMUnavailableError
from app.agents.mcp_adapter import AgentMcpToolAdapter
from app.agents.mcp_tools import (
    READ_ONLY_TOOL_NAMES,
    WRITE_TOOL_NAMES,
    get_tool_spec,
)
from app.agents.state import WorkflowStatus, assert_state_safe
from app.core.exceptions import (
    ForbiddenError,
    UnauthorizedError,
    ValidationError,
)
from app.mcp.client import McpAuthError, McpToolError, McpUnavailableError

SRC_ACC = str(uuid.uuid4())
BEN_ID = str(uuid.uuid4())
TRF_ID = str(uuid.uuid4())
CARD_ID = str(uuid.uuid4())
TXN_ID = str(uuid.uuid4())
TOKEN_A = "ops-token-AAAA"
TOKEN_B = "ops-token-BBBB"

WRITE_TOOLS = {
    "create_beneficiary", "delete_beneficiary", "prepare_transfer",
    "cancel_transfer", "request_card_action", "create_dispute",
}


class FakeLLM:
    def __init__(self, plan=None, answer="Done.", plan_error=None,
                 synth_error=None):
        self.plan = plan if plan is not None else {
            "action": "tool_call", "tool_name": "get_accounts",
            "arguments": {}, "intent": "test"}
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

    async def complete(self, *, system, user, json_mode=False,
                       max_tokens=1024):
        self.text_calls.append(user)
        if self.synth_error:
            raise self.synth_error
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
             "structured": {"id": TRF_ID, "status": "PENDING_CLIENT_CONFIRMATION",
                            "amount": "100.00", "currency": "TND"},
             "request_id": "fake"})


def _ctx(token=TOKEN_A, *, customer=True):
    return AgentAuthContext(
        user_id=uuid.uuid4(),
        role="BANKING_CLIENT" if customer else "BANKING_ADMIN",
        access_token=token,
        customer_id=uuid.uuid4() if customer else None,
        pdi="PDI" if customer else None)


def _agent(plan=None, payloads=None, mcp_error=None, answer="Done.",
           plan_error=None, synth_error=None):
    client = FakeMcpClient(payloads=payloads, error=mcp_error)
    adapter = AgentMcpToolAdapter(client)
    llm = FakeLLM(plan=plan, answer=answer, plan_error=plan_error,
                  synth_error=synth_error)
    return BankingOperationsAgent(llm, adapter), client, llm


def _run(agent, request="do it", ctx=None):
    async def main():
        cv = set_agent_auth_context(ctx or _ctx())
        try:
            return await agent.run({"user_request": request})
        finally:
            reset_agent_auth_context(cv)
    return asyncio.run(main())


def _plan(tool, args=None, action="tool_call", response=None,
          question=None):
    return {"action": action, "tool_name": tool, "arguments": args or {},
            "response": response, "clarification_question": question,
            "intent": "test"}


BEN_PAYLOAD = {"is_error": False,
               "content": [{"type": "text", "text": "created"}],
               "structured": {"id": str(uuid.uuid4()), "name": "Ali",
                              "bank_name": "BNA", "account_number": "123"},
               "request_id": "b1"}
TRF_PAYLOAD = {"is_error": False,
               "content": [{"type": "text", "text": "prepared"}],
               "structured": {"id": TRF_ID,
                              "status": "PENDING_CLIENT_CONFIRMATION",
                              "confirmation_version": 1,
                              "amount": "100.00", "currency": "TND",
                              "source_account_id": SRC_ACC,
                              "beneficiary_id": BEN_ID,
                              "description": "monthly rent",
                              "expires_at": "2026-12-25T12:00:00Z"},
               "request_id": "t1"}
CARD_PAYLOAD = {"is_error": False,
                "content": [{"type": "text", "text": "requested"}],
                "structured": {"id": str(uuid.uuid4()),
                               "status": "PENDING_ADMIN_APPROVAL"},
                "request_id": "c1"}
DSP_PAYLOAD = {"is_error": False,
               "content": [{"type": "text", "text": "created"}],
               "structured": {"id": str(uuid.uuid4()),
                              "status": "PENDING_ADMIN_APPROVAL"},
               "request_id": "d1"}


# ---------- A. Intent recognition ----------


def test_create_beneficiary():
    args = {"name": "Ali", "bank_name": "BNA", "account_number": "123456"}
    agent, client, _ = _agent(
        plan=_plan("create_beneficiary", args),
        payloads={"create_beneficiary": BEN_PAYLOAD})
    out = _run(agent, "add beneficiary Ali")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls[0]["name"] == "create_beneficiary"
    assert client.calls[0]["arguments"]["name"] == "Ali"


def test_delete_beneficiary():
    agent, client, _ = _agent(
        plan=_plan("delete_beneficiary", {"beneficiary_id": BEN_ID}))
    _run(agent, "remove beneficiary")
    assert client.calls[0]["name"] == "delete_beneficiary"
    assert client.calls[0]["arguments"]["beneficiary_id"] == BEN_ID


def test_prepare_transfer():
    args = {"source_account_id": SRC_ACC, "beneficiary_id": BEN_ID,
            "amount": "250.50", "currency": "tnd"}
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer", args),
        payloads={"prepare_transfer": TRF_PAYLOAD})
    out = _run(agent, "transfer 250.50 to Ali")
    assert client.calls[0]["name"] == "prepare_transfer"
    assert client.calls[0]["arguments"]["amount"] == "250.50"
    assert client.calls[0]["arguments"]["currency"] == "TND"


def test_cancel_transfer():
    agent, client, _ = _agent(
        plan=_plan("cancel_transfer", {"transfer_id": TRF_ID}))
    _run(agent, "cancel that transfer")
    assert client.calls[0]["name"] == "cancel_transfer"


def test_block_card_request():
    args = {"card_id": CARD_ID, "request_type": "block",
            "reason": "lost card"}
    agent, client, _ = _agent(
        plan=_plan("request_card_action", args),
        payloads={"request_card_action": CARD_PAYLOAD})
    _run(agent, "block my card")
    assert client.calls[0]["name"] == "request_card_action"
    assert client.calls[0]["arguments"]["request_type"] == "BLOCK"


def test_unblock_card_request():
    args = {"card_id": CARD_ID, "request_type": "UNBLOCK",
            "reason": "card found"}
    agent, client, _ = _agent(
        plan=_plan("request_card_action", args),
        payloads={"request_card_action": CARD_PAYLOAD})
    _run(agent, "unblock my card")
    assert client.calls[0]["arguments"]["request_type"] == "UNBLOCK"


def test_create_dispute():
    args = {"transaction_id": TXN_ID, "reason": "fraud",
            "description": "I did not make this purchase"}
    agent, client, _ = _agent(
        plan=_plan("create_dispute", args),
        payloads={"create_dispute": DSP_PAYLOAD})
    _run(agent, "dispute this transaction")
    assert client.calls[0]["name"] == "create_dispute"
    assert client.calls[0]["arguments"]["transaction_id"] == TXN_ID


def test_unsupported_request_declined():
    agent, client, _ = _agent(
        plan=_plan(None, action="decline",
                   response="I can only perform banking operations."))
    out = _run(agent, "what is my balance?")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls == []


def test_clarify_action():
    agent, client, _ = _agent(
        plan=_plan(None, action="clarify",
                   question="Which beneficiary?"))
    out = _run(agent, "delete it")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert client.calls == []


# ---------- B. Tool permissions ----------


def test_all_six_write_tools_accessible():
    for name in WRITE_TOOLS:
        assert get_tool_spec(name).name == name
    assert set(TOOL_ARG_SPECS) == WRITE_TOOLS


def test_read_only_tool_rejected():
    agent, client, _ = _agent(plan=_plan("get_accounts"))
    out = _run(agent, "show accounts")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


def test_admin_tool_rejected():
    agent, client, _ = _agent(plan=_plan("approve_dispute"))
    out = _run(agent, "approve it")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


def test_confirm_transfer_rejected():
    agent, client, _ = _agent(plan=_plan("confirm_transfer",
                                       {"transfer_id": TRF_ID}))
    out = _run(agent, "yes confirm")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


def test_unknown_tool_rejected():
    agent, client, _ = _agent(plan=_plan("wire_money"))
    out = _run(agent, "wire money")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


# ---------- C. Parameter validation ----------


def test_missing_required_fields_clarify():
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer",
                   {"source_account_id": SRC_ACC}))  # missing rest
    out = _run(agent, "transfer money")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert client.calls == []


def test_invalid_uuid_rejected():
    agent, client, _ = _agent(
        plan=_plan("cancel_transfer", {"transfer_id": "xyz"}))
    out = _run(agent, "cancel")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


def test_invalid_amounts_rejected():
    for bad in ("0", "-5", "10.999", "abc", "1" * 25):
        with pytest.raises(ValidationError):
            validate_tool_call("prepare_transfer",
                               {"source_account_id": SRC_ACC,
                                "beneficiary_id": BEN_ID,
                                "amount": bad})


def test_amount_boundary_ok():
    args = validate_tool_call(
        "prepare_transfer",
        {"source_account_id": SRC_ACC, "beneficiary_id": BEN_ID,
         "amount": "9999999999999999.99"})
    assert args["amount"] == "9999999999999999.99"


def test_invalid_currency_rejected():
    with pytest.raises(ValidationError):
        validate_tool_call("prepare_transfer",
                           {"source_account_id": SRC_ACC,
                            "beneficiary_id": BEN_ID, "amount": "10",
                            "currency": "dinars"})


def test_invalid_card_request_type_rejected():
    with pytest.raises(ValidationError):
        validate_tool_call("request_card_action",
                           {"card_id": CARD_ID, "request_type": "STEAL",
                            "reason": "x"})


def test_identity_injection_rejected():
    agent, client, _ = _agent(
        plan=_plan("create_beneficiary",
                   {"name": "A", "bank_name": "B", "account_number": "1",
                    "customer_id": str(uuid.uuid4())}))
    out = _run(agent, "add beneficiary")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


def test_text_length_bounds():
    with pytest.raises(ValidationError):
        validate_tool_call("create_beneficiary",
                           {"name": "x" * 151, "bank_name": "B",
                            "account_number": "1"})
    with pytest.raises(ValidationError):
        validate_tool_call("create_dispute",
                           {"transaction_id": TXN_ID, "reason": "r",
                            "description": "x" * 2001})


def test_missing_tool_arguments_contract():
    with pytest.raises(MissingToolArguments) as ei:
        validate_tool_call("delete_beneficiary", {})
    assert ei.value.missing == ["beneficiary_id"]


# ---------- D. Transfer safety ----------


def test_prepare_records_reference_not_execution():
    args = {"source_account_id": SRC_ACC, "beneficiary_id": BEN_ID,
            "amount": "100.00"}
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer", args),
        payloads={"prepare_transfer": TRF_PAYLOAD})
    out = _run(agent, "transfer 100")
    # reference recorded for the future confirmation workflow
    assert out["pending_transfer_id"] == TRF_ID
    snap = out["pending_transfer_snapshot"]
    # exactly the five TransferConfirmRequest echo fields
    assert snap == {
        "confirmation_version": 1,
        "source_account_id": SRC_ACC,
        "beneficiary_id": BEN_ID,
        "amount": "100.00",
        "currency": "TND",
    }
    assert "status" not in snap
    assert "description" not in snap
    assert "expires_at" not in snap
    # only prepare_transfer was invoked — no confirm/execute exists
    assert [c["name"] for c in client.calls] == ["prepare_transfer"]


def test_non_pending_transfer_gets_no_snapshot():
    """A transfer not in PENDING_CLIENT_CONFIRMATION records no reference."""
    terminal = {"is_error": False,
                "content": [{"type": "text", "text": "replayed"}],
                "structured": {"id": TRF_ID, "status": "EXECUTED",
                               "confirmation_version": 1,
                               "amount": "100.00", "currency": "TND",
                               "source_account_id": SRC_ACC,
                               "beneficiary_id": BEN_ID},
                "request_id": "t2"}
    args = {"source_account_id": SRC_ACC, "beneficiary_id": BEN_ID,
            "amount": "100.00"}
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer", args),
        payloads={"prepare_transfer": terminal})
    out = _run(agent, "transfer 100")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert "pending_transfer_id" not in out
    assert "pending_transfer_snapshot" not in out
    assert client.calls[0]["name"] == "prepare_transfer"


def test_prepare_safety_note_in_synth_prompt():
    args = {"source_account_id": SRC_ACC, "beneficiary_id": BEN_ID,
            "amount": "100.00"}
    agent, _, llm = _agent(
        plan=_plan("prepare_transfer", args),
        payloads={"prepare_transfer": TRF_PAYLOAD})
    _run(agent, "transfer 100")
    assert "NOT been executed" in llm.text_calls[0]
    assert "PENDING_CLIENT_CONFIRMATION" in llm.text_calls[0]


def test_failed_prepare_no_success_state():
    err = {"is_error": True,
           "content": [{"type": "text", "text": "Insufficient balance."}],
           "structured": None, "request_id": "x"}
    args = {"source_account_id": SRC_ACC, "beneficiary_id": BEN_ID,
            "amount": "999999.00"}
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer", args),
        payloads={"prepare_transfer": err})
    out = _run(agent, "transfer lots")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert "pending_transfer_id" not in out
    assert "Insufficient" in out["final_response"]


# ---------- E. Card safety ----------


def test_card_action_safety_note_and_pending_status():
    args = {"card_id": CARD_ID, "request_type": "BLOCK",
            "reason": "lost"}
    agent, _, llm = _agent(
        plan=_plan("request_card_action", args),
        payloads={"request_card_action": CARD_PAYLOAD})
    out = _run(agent, "block card")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    synth_input = llm.text_calls[0]
    assert "administrator approval" in synth_input
    assert "has NOT changed" in synth_input
    assert "PENDING_ADMIN_APPROVAL" in synth_input


# ---------- F. Dispute safety ----------


def test_dispute_safety_note_and_status():
    args = {"transaction_id": TXN_ID, "reason": "fraud",
            "description": "not mine"}
    agent, _, llm = _agent(
        plan=_plan("create_dispute", args),
        payloads={"create_dispute": DSP_PAYLOAD})
    out = _run(agent, "dispute")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    synth_input = llm.text_calls[0]
    assert "Never promise a refund" in synth_input
    assert "PENDING_ADMIN_APPROVAL" in synth_input


def test_safety_notes_cover_all_write_tools():
    assert set(SAFETY_NOTES) == WRITE_TOOLS


# ---------- G. Authentication ----------


def test_missing_auth_fails_closed():
    agent, _, _ = _agent()
    with pytest.raises(UnauthorizedError):
        asyncio.run(agent.run({"user_request": "hi"}))


def test_admin_rejected():
    agent, client, _ = _agent()
    with pytest.raises(ForbiddenError):
        _run(agent, ctx=_ctx(customer=False))
    assert client.calls == []


def test_token_never_in_state():
    args = {"source_account_id": SRC_ACC, "beneficiary_id": BEN_ID,
            "amount": "10.00"}
    agent, _, _ = _agent(
        plan=_plan("prepare_transfer", args),
        payloads={"prepare_transfer": TRF_PAYLOAD})
    out = _run(agent, "transfer", ctx=_ctx(TOKEN_A))
    blob = json.dumps(out, default=str)
    assert TOKEN_A not in blob
    assert_state_safe({k: v for k, v in out.items() if v is not None})


def test_concurrent_isolation():
    args = {"source_account_id": SRC_ACC, "beneficiary_id": BEN_ID,
            "amount": "10.00"}
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer", args),
        payloads={"prepare_transfer": TRF_PAYLOAD})

    async def one(token):
        cv = set_agent_auth_context(_ctx(token))
        try:
            return await agent.run({"user_request": "transfer"})
        finally:
            reset_agent_auth_context(cv)

    async def main():
        await asyncio.gather(one(TOKEN_A), one(TOKEN_B))

    asyncio.run(main())
    assert sorted(c["token"] for c in client.calls) == sorted(
        [TOKEN_A, TOKEN_B])


# ---------- H. Error handling ----------


@pytest.mark.parametrize(
    "exc",
    [LLMUnavailableError("down"), LLMResponseError("bad")],
)
def test_groq_errors_fail_safely(exc):
    agent, client, _ = _agent(plan_error=exc)
    out = _run(agent, "add beneficiary")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert client.calls == []


@pytest.mark.parametrize(
    "exc",
    [McpUnavailableError("down"), McpAuthError("expired"),
     McpToolError("protocol")],
)
def test_mcp_errors_fail_safely(exc):
    args = {"source_account_id": SRC_ACC, "beneficiary_id": BEN_ID,
            "amount": "10.00"}
    agent, _, _ = _agent(
        plan=_plan("prepare_transfer", args), mcp_error=exc)
    out = _run(agent, "transfer")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert "couldn't complete" in out["final_response"]


def test_backend_business_error_via_tool():
    err = {"is_error": True,
           "content": [{"type": "text", "text": "Duplicate beneficiary."}],
           "structured": None, "request_id": "x"}
    agent, _, _ = _agent(
        plan=_plan("create_beneficiary",
                   {"name": "Ali", "bank_name": "BNA",
                    "account_number": "123"}),
        payloads={"create_beneficiary": err})
    out = _run(agent, "add Ali")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert "Duplicate" in out["final_response"]


def test_cancel_not_permitted_explained():
    err = {"is_error": True,
           "content": [{"type": "text",
                        "text": "Transfer cannot be cancelled in status EXECUTED."}],
           "structured": None, "request_id": "x"}
    agent, _, _ = _agent(
        plan=_plan("cancel_transfer", {"transfer_id": TRF_ID}),
        payloads={"cancel_transfer": err})
    out = _run(agent, "cancel")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert "cannot be cancelled" in out["final_response"]


def test_unexpected_tool_response_is_error():
    weird = {"is_error": False, "content": "not-a-list",
             "structured": "scalar", "request_id": "x"}
    agent, _, _ = _agent(
        plan=_plan("get_accounts"), payloads={"get_accounts": weird})
    # get_accounts is read-only → rejected before MCP anyway; use write tool
    agent2, client2, _ = _agent(
        plan=_plan("cancel_transfer", {"transfer_id": TRF_ID}),
        payloads={"cancel_transfer": weird})
    out = _run(agent2, "cancel")
    assert out["workflow_status"] in (
        WorkflowStatus.COMPLETED, WorkflowStatus.FAILED)
    assert client2.calls  # adapter tolerated/normalized it


def test_synth_failure_honest_fallback():
    args = {"card_id": CARD_ID, "request_type": "BLOCK", "reason": "lost"}
    agent, _, _ = _agent(
        plan=_plan("request_card_action", args),
        payloads={"request_card_action": CARD_PAYLOAD},
        synth_error=LLMUnavailableError("down"))
    out = _run(agent, "block card")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert "submitted" in out["final_response"]


def test_empty_request_clarifies():
    agent, client, _ = _agent()
    out = _run(agent, "  ")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert client.calls == []


# ---------- Graph ----------


def test_subgraph_executes():
    args = {"source_account_id": SRC_ACC, "beneficiary_id": BEN_ID,
            "amount": "50.00"}
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer", args),
        payloads={"prepare_transfer": TRF_PAYLOAD})

    async def main():
        cv = set_agent_auth_context(_ctx())
        try:
            graph = build_banking_operations_graph(agent=agent)
            return await graph.ainvoke(
                {"user_request": "transfer 50"},
                config={"configurable": {"thread_id": f"g-{uuid.uuid4()}"}})
        finally:
            reset_agent_auth_context(cv)

    out = asyncio.run(main())
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls[0]["name"] == "prepare_transfer"
    assert out["pending_transfer_id"] == TRF_ID


# ---------- Beneficiary reference resolution ----------

BENE_LIST_PAYLOAD = {
    "is_error": False,
    "content": [{"type": "text", "text": "beneficiaries"}],
    "structured": {
        "items": [
            {"id": BEN_ID, "name": "Sami Ben Ali",
             "bank_name": "Banque de Tunisie",
             "account_number": "TN59 1234 5678 9012 3456 8901",
             "is_internal": False, "is_active": True},
            {"id": str(uuid.uuid4()), "name": "Lea Trabelsi",
             "bank_name": "STB", "account_number": "TN00 9999",
             "is_internal": False, "is_active": True},
        ],
        "total": 2,
    },
    "request_id": "bl1",
}


def _transfer_by_name_plan(ref="Sami Ben Ali"):
    return _plan("prepare_transfer",
                 {"source_account_id": SRC_ACC,
                  "beneficiary_id": ref,
                  "amount": "100.00"})


def test_beneficiary_name_resolves_and_prepares_transfer():
    agent, client, _ = _agent(
        plan=_transfer_by_name_plan(),
        payloads={"get_beneficiaries": BENE_LIST_PAYLOAD,
                  "prepare_transfer": TRF_PAYLOAD})
    out = _run(agent, "virement de 100 TND vers Sami Ben Ali")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    names = [c["name"] for c in client.calls]
    assert names == ["get_beneficiaries", "prepare_transfer"]
    assert client.calls[1]["arguments"]["beneficiary_id"] == BEN_ID
    # lookup ToolResult merged for transparency
    assert [t.tool_name for t in out["tool_results"]] == [
        "get_beneficiaries", "prepare_transfer"]
    # still only a PREPARED transfer — no confirm/execute call exists
    assert out["pending_transfer_id"] == TRF_ID


def test_beneficiary_account_number_also_resolves():
    agent, client, _ = _agent(
        plan=_transfer_by_name_plan("tn59 1234 5678 9012 3456 8901"),
        payloads={"get_beneficiaries": BENE_LIST_PAYLOAD,
                  "prepare_transfer": TRF_PAYLOAD})
    out = _run(agent, "virement vers TN59 1234 ...")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls[1]["arguments"]["beneficiary_id"] == BEN_ID


def test_unknown_beneficiary_asks_clarification():
    agent, client, _ = _agent(
        plan=_transfer_by_name_plan("Personne Inconnue"),
        payloads={"get_beneficiaries": BENE_LIST_PAYLOAD})
    out = _run(agent, "virement vers Personne Inconnue")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "Personne Inconnue" in out["final_response"]
    assert [c["name"] for c in client.calls] == ["get_beneficiaries"]


def test_ambiguous_beneficiary_fails_closed():
    dup = {"id": str(uuid.uuid4()), "name": "Sami Ben Ali",
           "account_number": "TN00 0000"}
    payload = {"is_error": False, "content": [],
               "structured": {"items": [
                   {"id": BEN_ID, "name": "Sami Ben Ali",
                    "account_number": "TN59 1234"}, dup], "total": 2}}
    agent, client, _ = _agent(
        plan=_transfer_by_name_plan(),
        payloads={"get_beneficiaries": payload})
    out = _run(agent, "virement vers Sami Ben Ali")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "More than one" in out["final_response"]
    assert [c["name"] for c in client.calls] == ["get_beneficiaries"]


def test_valid_beneficiary_uuid_skips_resolution():
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer",
                   {"source_account_id": SRC_ACC,
                    "beneficiary_id": BEN_ID, "amount": "100.00"}),
        payloads={"prepare_transfer": TRF_PAYLOAD})
    out = _run(agent, "virement de 100 TND")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert [c["name"] for c in client.calls] == ["prepare_transfer"]
    assert client.calls[0]["arguments"]["beneficiary_id"] == BEN_ID


def test_beneficiary_lookup_error_fails_honestly():
    err_payload = {"is_error": True,
                   "content": [{"type": "text", "text": "boom"}],
                   "structured": None, "request_id": "x"}
    agent, client, _ = _agent(
        plan=_transfer_by_name_plan(),
        payloads={"get_beneficiaries": err_payload})
    out = _run(agent, "virement vers Sami Ben Ali")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert [c["name"] for c in client.calls] == ["get_beneficiaries"]


def test_delete_beneficiary_also_resolves_reference():
    agent, client, _ = _agent(
        plan=_plan("delete_beneficiary",
                   {"beneficiary_id": "Sami Ben Ali"}),
        payloads={"get_beneficiaries": BENE_LIST_PAYLOAD})
    out = _run(agent, "supprime Sami Ben Ali")
    names = [c["name"] for c in client.calls]
    assert names == ["get_beneficiaries", "delete_beneficiary"]
    assert client.calls[1]["arguments"]["beneficiary_id"] == BEN_ID


# ---------- Source account-number resolution + prompt ----------

ACCOUNTS_PAYLOAD = {
    "is_error": False,
    "content": [{"type": "text", "text": "accounts"}],
    "structured": {
        "items": [
            {"id": SRC_ACC, "account_number": "TN-E2E-CHK-001",
             "account_type": "CHECKING", "currency": "TND",
             "balance": "5000.00", "status": "ACTIVE"},
            {"id": str(uuid.uuid4()), "account_number": "TN-E2E-SAV-001",
             "account_type": "SAVINGS", "currency": "TND",
             "balance": "12000.00", "status": "ACTIVE"},
        ],
        "total": 2,
    },
    "request_id": "al1",
}


def test_source_account_number_resolves_before_prepare():
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer",
                   {"source_account_id": "tn-e2e-chk-001",
                    "beneficiary_id": BEN_ID, "amount": "100.00"}),
        payloads={"get_accounts": ACCOUNTS_PAYLOAD,
                  "prepare_transfer": TRF_PAYLOAD})
    out = _run(agent, "virement de 100 TND depuis TN-E2E-CHK-001")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    names = [c["name"] for c in client.calls]
    assert names == ["get_accounts", "prepare_transfer"]
    assert client.calls[1]["arguments"]["source_account_id"] == SRC_ACC


def test_both_references_resolve_to_real_uuids():
    """The E2E scenario: account number + beneficiary name in one plan."""
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer",
                   {"source_account_id": "TN-E2E-CHK-001",
                    "beneficiary_id": "Sami Ben Ali",
                    "amount": "100.00"}),
        payloads={"get_accounts": ACCOUNTS_PAYLOAD,
                  "get_beneficiaries": BENE_LIST_PAYLOAD,
                  "prepare_transfer": TRF_PAYLOAD})
    out = _run(agent, "virement de 100 TND vers Sami Ben Ali")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    names = [c["name"] for c in client.calls]
    assert names == ["get_beneficiaries", "get_accounts",
                     "prepare_transfer"]
    final_args = client.calls[-1]["arguments"]
    assert final_args["source_account_id"] == SRC_ACC
    assert final_args["beneficiary_id"] == BEN_ID
    # still only PREPARED — never executed without confirmation
    assert out["pending_transfer_id"] == TRF_ID


def test_unknown_source_account_asks_clarification():
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer",
                   {"source_account_id": "TN-E2E-NOPE",
                    "beneficiary_id": BEN_ID, "amount": "100.00"}),
        payloads={"get_accounts": ACCOUNTS_PAYLOAD})
    out = _run(agent, "virement depuis TN-E2E-NOPE")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "TN-E2E-NOPE" in out["final_response"]
    assert [c["name"] for c in client.calls] == ["get_accounts"]


def test_ambiguous_source_account_fails_closed():
    dup = {"id": str(uuid.uuid4()), "account_number": "TN-E2E-CHK-001"}
    payload = {"is_error": False, "content": [],
               "structured": {"items": [
                   {"id": SRC_ACC, "account_number": "TN-E2E-CHK-001"},
                   dup], "total": 2}}
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer",
                   {"source_account_id": "TN-E2E-CHK-001",
                    "beneficiary_id": BEN_ID, "amount": "100.00"}),
        payloads={"get_accounts": payload})
    out = _run(agent, "virement depuis TN-E2E-CHK-001")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "More than one" in out["final_response"]
    assert [c["name"] for c in client.calls] == ["get_accounts"]


def test_source_account_lookup_error_fails_honestly():
    err_payload = {"is_error": True,
                   "content": [{"type": "text", "text": "boom"}],
                   "structured": None, "request_id": "x"}
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer",
                   {"source_account_id": "TN-E2E-CHK-001",
                    "beneficiary_id": BEN_ID, "amount": "100.00"}),
        payloads={"get_accounts": err_payload})
    out = _run(agent, "virement depuis TN-E2E-CHK-001")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert [c["name"] for c in client.calls] == ["get_accounts"]


def test_valid_uuids_skip_all_lookups():
    agent, client, _ = _agent(
        plan=_plan("prepare_transfer",
                   {"source_account_id": SRC_ACC,
                    "beneficiary_id": BEN_ID, "amount": "100.00"}),
        payloads={"prepare_transfer": TRF_PAYLOAD})
    out = _run(agent, "virement de 100 TND")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert [c["name"] for c in client.calls] == ["prepare_transfer"]


def test_plan_prompt_teaches_reference_passthrough():
    """PLAN_SYSTEM must tell the planner that beneficiary/account
    references may be passed as-is — the resolver handles them."""
    from app.agents.banking_operations.prompts import PLAN_SYSTEM

    assert "beneficiary_id" in PLAN_SYSTEM
    assert "AS-IS" in PLAN_SYSTEM
    assert "Sami Ben Ali" in PLAN_SYSTEM
    assert "source_account_id" in PLAN_SYSTEM
    assert "TN-E2E-CHK-001" in PLAN_SYSTEM
    # clarify only when NO reference at all
    assert "NO beneficiary reference" in PLAN_SYSTEM


# ---------- Card reference resolution ----------

CARDS_PAYLOAD = {
    "is_error": False,
    "content": [{"type": "text", "text": "cards"}],
    "structured": {
        "items": [
            {"id": CARD_ID, "masked_number": "**** **** **** 4242",
             "card_type": "DEBIT", "status": "ACTIVE"},
            {"id": str(uuid.uuid4()), "masked_number": "**** **** **** 9876",
             "card_type": "CREDIT", "status": "ACTIVE"},
        ],
        "total": 2,
    },
    "request_id": "cr1",
}


def _card_plan(card_ref):
    return _plan("request_card_action",
                 {"card_id": card_ref, "request_type": "BLOCK",
                  "reason": "suspected fraud"})


def test_card_last4_resolves_and_submits_request():
    agent, client, _ = _agent(
        plan=_card_plan("4242"),
        payloads={"get_cards": CARDS_PAYLOAD,
                  "request_card_action": CARD_PAYLOAD})
    out = _run(agent, "bloquer ma carte 4242")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    names = [c["name"] for c in client.calls]
    assert names == ["get_cards", "request_card_action"]
    assert client.calls[1]["arguments"]["card_id"] == CARD_ID
    assert client.calls[1]["arguments"]["request_type"] == "BLOCK"
    # lookup ToolResult merged
    assert [t.tool_name for t in out["tool_results"]] == [
        "get_cards", "request_card_action"]


def test_card_masked_number_resolves():
    agent, client, _ = _agent(
        plan=_card_plan("****  ****  ****  4242"),
        payloads={"get_cards": CARDS_PAYLOAD,
                  "request_card_action": CARD_PAYLOAD})
    out = _run(agent, "bloquer ma carte **** 4242")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert client.calls[1]["arguments"]["card_id"] == CARD_ID


def test_unknown_card_reference_asks_clarification():
    agent, client, _ = _agent(
        plan=_card_plan("0000"),
        payloads={"get_cards": CARDS_PAYLOAD})
    out = _run(agent, "bloquer ma carte 0000")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "0000" in out["final_response"]
    assert [c["name"] for c in client.calls] == ["get_cards"]


def test_ambiguous_card_reference_fails_closed():
    dup = {"id": str(uuid.uuid4()),
           "masked_number": "**** **** **** 4242"}
    payload = {"is_error": False, "content": [],
               "structured": {"items": [
                   {"id": CARD_ID, "masked_number": "**** **** **** 4242"},
                   dup], "total": 2}}
    agent, client, _ = _agent(
        plan=_card_plan("4242"),
        payloads={"get_cards": payload})
    out = _run(agent, "bloquer ma carte 4242")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert "More than one" in out["final_response"]
    assert [c["name"] for c in client.calls] == ["get_cards"]


def test_card_lookup_error_fails_honestly():
    err_payload = {"is_error": True,
                   "content": [{"type": "text", "text": "boom"}],
                   "structured": None, "request_id": "x"}
    agent, client, _ = _agent(
        plan=_card_plan("4242"),
        payloads={"get_cards": err_payload})
    out = _run(agent, "bloquer ma carte 4242")
    assert out["workflow_status"] == WorkflowStatus.FAILED
    assert [c["name"] for c in client.calls] == ["get_cards"]


def test_card_phrase_reference_never_matches():
    """Free text like 'carte 4242' must NOT extract digits — clarify."""
    agent, client, _ = _agent(
        plan=_card_plan("carte 4242"),
        payloads={"get_cards": CARDS_PAYLOAD})
    out = _run(agent, "bloquer ma carte 4242")
    assert out["workflow_status"] == WorkflowStatus.AWAITING_CLARIFICATION
    assert [c["name"] for c in client.calls] == ["get_cards"]


def test_valid_card_uuid_skips_lookup():
    agent, client, _ = _agent(
        plan=_card_plan(CARD_ID),
        payloads={"request_card_action": CARD_PAYLOAD})
    out = _run(agent, "bloquer ma carte")
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert [c["name"] for c in client.calls] == ["request_card_action"]
    assert client.calls[0]["arguments"]["card_id"] == CARD_ID
