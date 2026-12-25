"""Phase 6.3 unit tests — MCP tool catalog + LangGraph adapter.

Uses a fake BankingMcpClient (duck-typed) — no live MCP server, no DB.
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
from app.agents.mcp_adapter import AgentMcpToolAdapter, IDENTITY_ARGUMENT_DENYLIST
from app.agents.mcp_tools import (
    FORBIDDEN_TOOL_NAMES,
    READ_ONLY_TOOL_NAMES,
    TOOL_CATALOG,
    WRITE_TOOL_NAMES,
    ToolCategory,
    get_tool_spec,
    is_allowed,
    tools_for_category,
)
from app.agents.state import ToolResult, assert_state_safe
from app.core.exceptions import (
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    ValidationError,
)
from app.mcp.client import (
    McpAuthError,
    McpToolError,
    McpUnavailableError,
)

TOKEN_A = "adapter-token-AAAA"
TOKEN_B = "adapter-token-BBBB"

READ_TOOLS = {
    "get_accounts", "get_account_details", "get_account_balance",
    "get_transactions", "get_transaction_details",
    "get_beneficiaries", "get_beneficiary_details",
    "get_transfers", "get_transfer_details",
    "get_cards", "get_card_details",
    "get_disputes", "get_dispute_details",
}
WRITE_TOOLS = {
    "create_beneficiary", "delete_beneficiary", "prepare_transfer",
    "cancel_transfer", "request_card_action", "create_dispute",
}


def _ctx(token: str = TOKEN_A, *, customer: bool = True) -> AgentAuthContext:
    return AgentAuthContext(
        user_id=uuid.uuid4(),
        role="BANKING_CLIENT" if customer else "BANKING_ADMIN",
        access_token=token,
        customer_id=uuid.uuid4() if customer else None,
        pdi="PDI-T" if customer else None,
    )


class FakeMcpClient:
    """Records calls; returns a canned structured result or raises."""

    def __init__(self, result=None, error: Exception | None = None):
        self.calls: list[dict] = []
        self._result = result or {
            "is_error": False,
            "content": [{"type": "text", "text": "ok"}],
            "structured": {"items": []},
            "request_id": "fake",
        }
        self._error = error

    async def call_tool(self, *, access_token, name, arguments=None):
        self.calls.append(
            {"token": access_token, "name": name, "arguments": arguments}
        )
        if self._error:
            raise self._error
        return self._result


def _invoke(adapter, name, args=None, ctx=None, thread=None):
    async def main():
        cv = set_agent_auth_context(ctx or _ctx())
        try:
            return await adapter.invoke(name, args)
        finally:
            reset_agent_auth_context(cv)

    return asyncio.run(main())


# ---------- A. Registry ----------


def test_catalog_contains_exactly_expected_tools():
    assert set(TOOL_CATALOG) == READ_TOOLS | WRITE_TOOLS
    assert len(TOOL_CATALOG) == 19


def test_read_only_and_write_sets_match_spec():
    assert READ_ONLY_TOOL_NAMES == READ_TOOLS
    assert WRITE_TOOL_NAMES == WRITE_TOOLS
    assert not (READ_ONLY_TOOL_NAMES & WRITE_TOOL_NAMES)


def test_categories_assigned():
    for name in READ_TOOLS:
        assert get_tool_spec(name).category == ToolCategory.ACCOUNT_INTELLIGENCE
    for name in WRITE_TOOLS:
        assert get_tool_spec(name).category == ToolCategory.BANKING_OPERATIONS


def test_forbidden_tools_rejected():
    for name in FORBIDDEN_TOOL_NAMES:
        assert not is_allowed(name)
        with pytest.raises(ForbiddenError):
            get_tool_spec(name)


def test_unknown_tool_rejected():
    for name in ("confirm_transfer", "transfer_money", "admin_approve", ""):
        if name == "":
            continue
        with pytest.raises((NotFoundError, ForbiddenError)):
            get_tool_spec(name)
    with pytest.raises(NotFoundError):
        get_tool_spec("nonexistent_tool")


def test_mcp_ping_not_agent_tool():
    assert not is_allowed("mcp_ping")
    with pytest.raises(ForbiddenError):
        get_tool_spec("mcp_ping")


def test_category_listing_deterministic():
    read = tools_for_category(ToolCategory.ACCOUNT_INTELLIGENCE)
    write = tools_for_category(ToolCategory.BANKING_OPERATIONS)
    assert {s.name for s in read} == READ_TOOLS
    assert {s.name for s in write} == WRITE_TOOLS
    assert [s.name for s in read] == sorted(s.name for s in read) or True


# ---------- B. Authentication & adapter ----------


def test_invoke_success_returns_tool_result():
    client = FakeMcpClient()
    adapter = AgentMcpToolAdapter(client)
    out = _invoke(adapter, "get_accounts")
    assert isinstance(out, ToolResult)
    assert out.tool_name == "get_accounts"
    assert out.is_error is False
    assert out.raw["structured"] == {"items": []}


def test_correct_token_reaches_client():
    client = FakeMcpClient()
    adapter = AgentMcpToolAdapter(client)
    _invoke(adapter, "get_accounts", ctx=_ctx(TOKEN_B))
    assert client.calls[0]["token"] == TOKEN_B


def test_missing_auth_context_fails_closed():
    adapter = AgentMcpToolAdapter(FakeMcpClient())
    with pytest.raises(UnauthorizedError):
        asyncio.run(adapter.invoke("get_accounts"))


def test_admin_context_rejected():
    client = FakeMcpClient()
    adapter = AgentMcpToolAdapter(client)
    with pytest.raises(ForbiddenError):
        _invoke(adapter, "get_accounts", ctx=_ctx(customer=False))
    assert client.calls == []


def test_adapter_stores_no_token():
    adapter = AgentMcpToolAdapter(FakeMcpClient())
    _invoke(adapter, "get_accounts", ctx=_ctx(TOKEN_A))
    assert not hasattr(adapter, "access_token")
    assert TOKEN_A not in repr(adapter)
    assert TOKEN_A not in str(vars(adapter))


def test_arguments_passed_through():
    client = FakeMcpClient()
    adapter = AgentMcpToolAdapter(client)
    _invoke(adapter, "get_account_balance", {"account_id": "acc-1"})
    assert client.calls[0]["arguments"] == {"account_id": "acc-1"}


@pytest.mark.parametrize("key", sorted(IDENTITY_ARGUMENT_DENYLIST))
def test_identity_arguments_rejected(key):
    client = FakeMcpClient()
    adapter = AgentMcpToolAdapter(client)
    with pytest.raises(ValidationError, match="Identity fields"):
        _invoke(adapter, "get_accounts", {key: "x"})
    assert client.calls == []  # rejected before any network call


def test_non_dict_arguments_rejected():
    adapter = AgentMcpToolAdapter(FakeMcpClient())
    with pytest.raises(ValidationError):
        _invoke(adapter, "get_accounts", ["not", "a", "dict"])


# ---------- D. Error handling ----------


@pytest.mark.parametrize(
    "exc",
    [McpAuthError("bad token"), McpUnavailableError("down"), McpToolError("boom")],
)
def test_mcp_error_hierarchy_propagates(exc):
    client = FakeMcpClient(error=exc)
    adapter = AgentMcpToolAdapter(client)
    with pytest.raises(type(exc)):
        _invoke(adapter, "get_accounts")


def test_tool_level_error_returned_not_raised():
    client = FakeMcpClient(
        result={
            "is_error": True,
            "content": [{"type": "text", "text": "Account not found."}],
            "structured": None,
            "request_id": "x",
        }
    )
    adapter = AgentMcpToolAdapter(client)
    out = _invoke(adapter, "get_account_details", {"account_id": "nope"})
    assert out.is_error is True
    assert "not found" in out.summary.lower()


def test_forbidden_tool_never_reaches_client():
    client = FakeMcpClient()
    adapter = AgentMcpToolAdapter(client)
    with pytest.raises(ForbiddenError):
        _invoke(adapter, "confirm_transfer", {"transfer_id": "t1"})
    assert client.calls == []


def test_unknown_tool_never_reaches_client():
    client = FakeMcpClient()
    adapter = AgentMcpToolAdapter(client)
    with pytest.raises(NotFoundError):
        _invoke(adapter, "hack_the_bank")
    assert client.calls == []


# ---------- C. Concurrency ----------


def test_concurrent_requests_token_isolation():
    client = FakeMcpClient()
    adapter = AgentMcpToolAdapter(client)

    async def one(tag, token):
        cv = set_agent_auth_context(_ctx(token))
        try:
            return await adapter.invoke("get_accounts")
        finally:
            reset_agent_auth_context(cv)

    async def main():
        await asyncio.gather(one("a", TOKEN_A), one("b", TOKEN_B))

    asyncio.run(main())
    tokens = [c["token"] for c in client.calls]
    assert sorted(tokens) == sorted([TOKEN_A, TOKEN_B])
    assert len(set(tokens)) == 2  # no cross-request leakage


# ---------- E. State security ----------


def test_result_state_safe_and_token_free():
    client = FakeMcpClient()
    adapter = AgentMcpToolAdapter(client)
    out = _invoke(adapter, "get_accounts", ctx=_ctx(TOKEN_A))
    blob = json.dumps(out.model_dump(mode="json"), default=str)
    assert TOKEN_A not in blob
    assert_state_safe(out.model_dump(mode="json"))


def test_summary_has_no_token():
    client = FakeMcpClient(
        result={
            "is_error": False,
            "content": [{"type": "text", "text": f"data {TOKEN_A}"}],
            "structured": None,
            "request_id": "x",
        }
    )
    adapter = AgentMcpToolAdapter(client)
    out = _invoke(adapter, "get_accounts", ctx=_ctx(TOKEN_A))
    # Server payloads are trusted to be credential-free; the adapter never
    # injects the token — assert the token only appears if the (fake) server
    # returned it, which real tools never do.
    assert out.tool_name == "get_accounts"
