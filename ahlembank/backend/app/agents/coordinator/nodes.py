"""Coordinator nodes and parent graph (Phase 6.6).

Graph structure::

    START → intake → classify_intent ─┬─ account_intelligence (subgraph) ─┐
                                      ├─ banking_operations (subgraph) ──┤
                                      └─ END (clarify/unsupported/fail) ─┤
                                              specialists → synthesis → END

The Coordinator classifies via Groq (advisory), validates deterministically
(classifier.py), and routes ONLY to the two authorized subgraphs. It never
calls MCP tools, never touches identity, and never fabricates results —
synthesis passes through the specialist's actual output.
"""

from __future__ import annotations

import logging
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents.auth import require_customer_agent_context
from app.agents.coordinator.classifier import resolve_classification
from app.agents.coordinator.prompts import (
    CLASSIFY_SYSTEM,
    build_classify_user_prompt,
)
from app.agents.llm import LLMError
from app.agents.state import BankingState, WorkflowStatus

logger = logging.getLogger(__name__)


def _extract_user_request(state: BankingState) -> str:
    request = (state.get("user_request") or "").strip()
    if request:
        return request
    for msg in reversed(state.get("messages") or []):
        if getattr(msg, "type", None) == "human":
            content = msg.content
            if isinstance(content, str):
                return content.strip()
            if isinstance(content, list):
                texts = [
                    p.get("text", "")
                    for p in content
                    if isinstance(p, dict) and p.get("type") == "text"
                ]
                return " ".join(t for t in texts if t).strip()
    return ""


def classify_node(llm: Any):
    """Async node: LLM classification → deterministic routing decision."""

    async def node(state: BankingState) -> dict[str, Any]:
        require_customer_agent_context()  # fail closed
        request = _extract_user_request(state)
        step = (state.get("workflow_step") or 0) + 1
        if not request:
            return {
                "workflow_status": WorkflowStatus.AWAITING_CLARIFICATION,
                "workflow_step": step,
                "pending_clarification_question": (
                    "How can I help you today?"
                ),
                "final_response": "How can I help you today?",
            }
        try:
            plan = await llm.complete_json(
                system=CLASSIFY_SYSTEM,
                user=build_classify_user_prompt(request),
                max_tokens=400,
            )
        except LLMError as exc:
            return {
                "workflow_status": WorkflowStatus.FAILED,
                "workflow_step": step,
                "error_info": {"code": "CLASSIFY_LLM_ERROR"},
                "last_tool_error": exc.message[:200],
                "final_response": (
                    "I'm sorry, I couldn't understand your request right "
                    "now. Please try again."
                ),
            }

        cls = resolve_classification(plan)
        detected = cls.intent.value if cls.intent else None

        if cls.kind == "route":
            return {
                "workflow_status": WorkflowStatus.ROUTED,
                "workflow_step": step,
                "detected_intent": detected,
                "selected_agent": cls.target_agent,
            }
        if cls.kind == "clarify":
            return {
                "workflow_status": WorkflowStatus.AWAITING_CLARIFICATION,
                "workflow_step": step,
                "detected_intent": detected,
                "pending_clarification_question": cls.question,
                "final_response": cls.question,
            }
        if cls.kind == "unsupported":
            return {
                "workflow_status": WorkflowStatus.COMPLETED,
                "workflow_step": step,
                "detected_intent": detected,
                "final_response": cls.response,
            }
        # failed — invalid/malformed classification
        return {
            "workflow_status": WorkflowStatus.FAILED,
            "workflow_step": step,
            "error_info": {"code": "CLASSIFICATION_INVALID"},
            "final_response": (
                "I'm sorry, I couldn't process that request. "
                "Please try rephrasing."
            ),
        }

    return node


def route_after_classify(state: BankingState) -> str:
    """Deterministic conditional edge — the only router in the system.

    LLM output never reaches this function as a node name; it was already
    validated into selected_agent by resolve_classification.
    """
    status = state.get("workflow_status")
    if status in (
        WorkflowStatus.AWAITING_CLARIFICATION,
        WorkflowStatus.COMPLETED,
        WorkflowStatus.FAILED,
        WorkflowStatus.CANCELLED,
    ):
        return "end"
    agent = state.get("selected_agent")
    if agent == "account_intelligence":
        return "account_intelligence"
    if agent == "banking_operations":
        return "banking_operations"
    return "end"  # safe default — never route on unvalidated input


def synthesis_node(state: BankingState) -> dict[str, Any]:
    """Coordinator synthesis — pass-through of the specialist's result.

    Specialists already produce the customer-facing final_response and the
    correct terminal status; the Coordinator adds nothing the specialist
    didn't verify. It only guarantees a non-empty response and marks the
    step.
    """
    status = state.get("workflow_status")
    update: dict[str, Any] = {
        "workflow_step": (state.get("workflow_step") or 0) + 1,
    }
    if status == WorkflowStatus.ROUTED:
        update["workflow_status"] = WorkflowStatus.COMPLETED
    if not state.get("final_response"):
        update["final_response"] = (
            "I processed your request. Please check the result in your "
            "banking app for the latest status."
        )
    return update


def _intake_node(state: BankingState) -> dict[str, Any]:
    from app.agents.graph import intake_node

    return intake_node(state)


def build_coordinator_graph(
    *,
    llm: Any,
    account_intelligence: Any = None,
    banking_operations: Any = None,
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """Compile the full coordinator graph.

    ``account_intelligence`` / ``banking_operations`` are the compiled
    specialist subgraphs (or node callables for tests). When None, the
    production subgraphs are built from settings — requiring
    GROQ_API_KEY and MCP_SERVER_URL.
    """
    if checkpointer is None:
        from langgraph.checkpoint.memory import MemorySaver

        checkpointer = MemorySaver()

    if account_intelligence is None or banking_operations is None:
        from app.agents.account_intelligence.nodes import (
            build_account_intelligence_graph,
        )
        from app.agents.banking_operations.nodes import (
            build_banking_operations_graph,
        )

        account_intelligence = account_intelligence or (
            build_account_intelligence_graph()
        )
        banking_operations = banking_operations or (
            build_banking_operations_graph()
        )

    graph = StateGraph(BankingState)
    graph.add_node("intake", _intake_node)
    graph.add_node("classify_intent", classify_node(llm))
    graph.add_node("account_intelligence", account_intelligence)
    graph.add_node("banking_operations", banking_operations)
    graph.add_node("synthesis", synthesis_node)

    graph.set_entry_point("intake")
    graph.add_edge("intake", "classify_intent")
    graph.add_conditional_edges(
        "classify_intent",
        route_after_classify,
        {
            "account_intelligence": "account_intelligence",
            "banking_operations": "banking_operations",
            "end": END,
        },
    )
    graph.add_edge("account_intelligence", "synthesis")
    graph.add_edge("banking_operations", "synthesis")
    graph.add_edge("synthesis", END)
    return graph.compile(checkpointer=checkpointer)
