"""Phase 6.2 unit tests — LangGraph foundation, state, auth isolation.

No LLM, no MCP, no business logic: verifies the graph skeleton, state schema,
runtime auth context isolation, and credential-exclusion guarantees.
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
    get_agent_auth_context,
    require_customer_agent_context,
    reset_agent_auth_context,
    set_agent_auth_context,
)
from app.agents.checkpoints import get_checkpointer
from app.agents.graph import build_graph
from app.agents.state import (
    AgentIntent,
    BankingState,
    ToolResult,
    WorkflowStatus,
    assert_state_safe,
)
from app.core.exceptions import (
    ForbiddenError,
    ServiceUnavailableError,
    UnauthorizedError,
)

TOKEN_A = "access-token-AAAA-distinctive"
TOKEN_B = "access-token-BBBB-distinctive"


def _ctx(token: str = TOKEN_A, *, customer: bool = True) -> AgentAuthContext:
    return AgentAuthContext(
        user_id=uuid.uuid4(),
        role="BANKING_CLIENT" if customer else "BANKING_ADMIN",
        access_token=token,
        customer_id=uuid.uuid4() if customer else None,
        pdi="PDI-T" if customer else None,
    )


def _run(graph, state=None, thread="t1", ctx=None):
    """Invoke the graph with an auth context bound for the call."""

    async def main():
        token = set_agent_auth_context(ctx or _ctx())
        try:
            return await graph.ainvoke(
                state or {"user_request": "hello"},
                config={"configurable": {"thread_id": thread}},
            )
        finally:
            reset_agent_auth_context(token)

    return asyncio.run(main())


# ---------- State ----------


def test_state_enums_and_tool_result():
    assert AgentIntent.ACCOUNT_QUERY.value == "ACCOUNT_QUERY"
    assert WorkflowStatus.COMPLETED.value == "COMPLETED"
    tr = ToolResult(tool_name="get_accounts", is_error=False, summary="ok")
    assert tr.tool_name == "get_accounts"


def test_assert_state_safe_accepts_clean_state():
    assert_state_safe(
        {
            "user_request": "hi",
            "workflow_status": "COMPLETED",
            "tool_results": [{"tool_name": "get_accounts"}],
            "pending_transfer_snapshot": {"amount": "10.00"},
        }
    )


@pytest.mark.parametrize(
    "bad_key",
    ["access_token", "refresh_token", "password", "jwt", "authorization"],
)
def test_assert_state_safe_rejects_credentials(bad_key):
    with pytest.raises(ValueError, match="Sensitive key"):
        assert_state_safe({"nested": {bad_key: "x"}})


# ---------- Graph ----------


def test_graph_compiles_and_executes():
    graph = build_graph()
    out = _run(graph)
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert out["final_response"] == "Request received."
    assert out["workflow_step"] == 2


def test_missing_auth_context_fails_closed():
    graph = build_graph()

    async def main():
        with pytest.raises(UnauthorizedError):
            await graph.ainvoke(
                {"user_request": "hi"},
                config={"configurable": {"thread_id": "noauth"}},
            )

    asyncio.run(main())


def test_non_customer_context_rejected():
    graph = build_graph()
    with pytest.raises(ForbiddenError):
        _run(graph, ctx=_ctx(customer=False))


def test_state_transition_intake_to_complete():
    graph = build_graph()
    out = _run(graph)
    assert out["workflow_status"] == WorkflowStatus.COMPLETED
    assert "IN_PROGRESS" not in str(out["workflow_status"])


# ---------- Checkpoint / token exclusion ----------


def test_access_token_never_in_checkpointed_state():
    graph = build_graph()
    thread = f"tokcheck-{uuid.uuid4()}"
    _run(graph, thread=thread)

    async def main():
        snap = await graph.aget_state(
            {"configurable": {"thread_id": thread}}
        )
        return snap

    snap = asyncio.run(main())
    serialized = json.dumps(snap.values, default=str)
    assert TOKEN_A not in serialized
    assert_state_safe(snap.values)


def test_thread_isolation_between_requests():
    graph = build_graph()
    t1, t2 = f"iso-{uuid.uuid4()}", f"iso-{uuid.uuid4()}"
    _run(graph, {"user_request": "first"}, thread=t1, ctx=_ctx(TOKEN_A))
    _run(graph, {"user_request": "second"}, thread=t2, ctx=_ctx(TOKEN_B))

    async def main():
        s1 = await graph.aget_state({"configurable": {"thread_id": t1}})
        s2 = await graph.aget_state({"configurable": {"thread_id": t2}})
        return s1.values["user_request"], s2.values["user_request"]

    assert asyncio.run(main()) == ("first", "second")


def test_context_reset_after_run():
    graph = build_graph()
    _run(graph)
    with pytest.raises(UnauthorizedError):
        get_agent_auth_context()


def test_concurrent_requests_isolated():
    """Two simultaneous invocations keep separate auth contexts."""
    graph = build_graph()
    seen = {}

    async def one(tag, token, thread):
        ctx = _ctx(token)
        cv = set_agent_auth_context(ctx)
        try:
            out = await graph.ainvoke(
                {"user_request": tag},
                config={"configurable": {"thread_id": thread}},
            )
            seen[tag] = out["workflow_status"]
        finally:
            reset_agent_auth_context(cv)

    async def main():
        await asyncio.gather(
            one("A", TOKEN_A, f"cA-{uuid.uuid4()}"),
            one("B", TOKEN_B, f"cB-{uuid.uuid4()}"),
        )

    asyncio.run(main())
    assert seen == {"A": WorkflowStatus.COMPLETED, "B": WorkflowStatus.COMPLETED}
    with pytest.raises(UnauthorizedError):
        get_agent_auth_context()


# ---------- Auth context hygiene ----------


def test_token_not_in_dataclass_repr():
    ctx = _ctx()
    assert TOKEN_A not in repr(ctx)
    assert "access_token" not in repr(ctx)


def test_require_customer_context_returns_ctx():
    ctx = _ctx()
    cv = set_agent_auth_context(ctx)
    try:
        assert require_customer_agent_context() is ctx
    finally:
        reset_agent_auth_context(cv)


# ---------- Checkpointer factory ----------


def test_default_checkpointer_is_memory():
    from langgraph.checkpoint.memory import MemorySaver

    cp = get_checkpointer("memory")
    assert isinstance(cp, MemorySaver)


def test_sync_postgres_checkpointer_fails_with_guidance():
    with pytest.raises(ServiceUnavailableError, match="open_agent_checkpointer"):
        get_checkpointer("postgres")


def test_unknown_checkpointer_backend_rejected():
    with pytest.raises(ServiceUnavailableError):
        get_checkpointer("redis")
