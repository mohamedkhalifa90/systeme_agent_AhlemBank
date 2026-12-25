"""Minimal LangGraph foundation graph (Phase 6.2).

Structure only — NO agent reasoning, NO LLM calls, NO MCP calls, NO business
routing. Two deterministic nodes:

    START → intake → completion → END

``intake`` validates the runtime AgentAuthContext (fails closed when absent
or non-customer) and marks the workflow IN_PROGRESS.
``completion`` marks COMPLETED with a placeholder response.

Specialist routing, classification, and workflows arrive in Phase 6.3+.
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents.auth import require_customer_agent_context
from app.agents.state import BankingState, WorkflowStatus


def intake_node(state: BankingState) -> dict[str, Any]:
    """Validate runtime auth context; fail closed before any work."""
    require_customer_agent_context()
    return {
        "workflow_status": WorkflowStatus.IN_PROGRESS,
        "workflow_step": 1,
        "selected_agent": "coordinator",
    }


def completion_node(state: BankingState) -> dict[str, Any]:
    """Terminal placeholder — real synthesis arrives with the Coordinator."""
    return {
        "workflow_status": WorkflowStatus.COMPLETED,
        "workflow_step": (state.get("workflow_step") or 0) + 1,
        "final_response": "Request received.",
    }


def build_graph(
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """Compile the minimal foundation graph.

    ``checkpointer`` defaults to an in-memory MemorySaver (development/tests).
    Use ``open_agent_checkpointer()`` for the PostgreSQL backend.
    """
    if checkpointer is None:
        from langgraph.checkpoint.memory import MemorySaver

        checkpointer = MemorySaver()

    graph = StateGraph(BankingState)
    graph.add_node("intake", intake_node)
    graph.add_node("completion", completion_node)
    graph.set_entry_point("intake")
    graph.add_edge("intake", "completion")
    graph.add_edge("completion", END)
    return graph.compile(checkpointer=checkpointer)
