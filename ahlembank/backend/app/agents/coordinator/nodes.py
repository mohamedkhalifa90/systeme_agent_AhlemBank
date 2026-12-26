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
from app.agents.diag import log_stage, mask_value
from app.agents.coordinator.prompts import (
    CLASSIFY_SYSTEM,
    build_classify_user_prompt,
)
from app.agents.llm import LLMError
from app.agents.pending_operation import (
    as_intent,
    build_pending_update,
    clear_pending_update,
    get_pending_operation,
    intent_value,
)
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

        pending = get_pending_operation(state)
        pending_agent = pending.get("target_agent")
        pending_intent = pending.get("intent")
        cls_intent = intent_value(cls.intent)
        concrete_change = (
            cls.kind == "route"
            and pending_agent
            and cls.target_agent != pending_agent
            or (
                cls.kind == "route"
                and pending_agent
                and cls_intent not in (None, "GENERAL", "CLARIFY")
                and pending_intent not in (None, "GENERAL", "CLARIFY")
                and cls_intent != pending_intent
            )
        )
        log_stage(
            "COORDINATOR_CLASSIFICATION",
            raw_plan=mask_value(plan),
            cls_kind=cls.kind,
            cls_intent=cls_intent,
            cls_target=cls.target_agent,
            cls_question=mask_value(cls.question),
            cls_response=mask_value(cls.response),
            pending_intent=pending_intent,
            pending_agent=pending_agent,
            pending_tool=pending.get("tool_name"),
            pending_collected=mask_value(pending.get("collected_args")),
            pending_missing=pending.get("missing_args"),
            deterministic_resume=bool(
                pending_agent and cls.kind in ("clarify", "failed")
            ),
            pending_preserved=bool(
                pending_agent
                and cls.kind == "route"
                and not concrete_change
            ),
            pending_cleared=bool(
                pending_agent and (concrete_change or cls.kind == "unsupported")
            ),
        )

        # --- Pending-operation resume (multi-turn clarification) ---
        # When a previous turn ended awaiting clarification, an ambiguous
        # classifier outcome must NOT destroy the pending workflow: resume
        # the recorded route deterministically. A confident route to a
        # DIFFERENT agent/intent is a topic change and clears the pending
        # operation; the same route keeps it so the specialist can merge
        # previously collected arguments.
        if pending_agent:
            if cls.kind in ("clarify", "failed"):
                # Ambiguous outcome — resume the pending workflow
                # deterministically; never erase context on ambiguity.
                return {
                    "workflow_status": WorkflowStatus.ROUTED,
                    "workflow_step": step,
                    "detected_intent": as_intent(pending.get("intent")),
                    "selected_agent": pending_agent,
                    # pending_operation intentionally untouched — the
                    # checkpoint retains it for the specialist to merge.
                }
            if cls.kind == "route":
                pending_intent = pending.get("intent")
                cls_intent = intent_value(cls.intent)
                # An unasserted intent (null/GENERAL/CLARIFY) or one equal
                # to the pending intent is NOT a topic change — real LLMs
                # often omit intent on short clarification replies.
                concrete_change = (
                    cls_intent not in (None, "GENERAL", "CLARIFY")
                    and pending_intent not in (None, "GENERAL", "CLARIFY")
                    and cls_intent != pending_intent
                )
                if cls.target_agent != pending_agent or concrete_change:
                    # Confident different workflow → topic change.
                    return {
                        "workflow_status": WorkflowStatus.ROUTED,
                        "workflow_step": step,
                        "detected_intent": detected,
                        "selected_agent": cls.target_agent,
                        **clear_pending_update(),
                    }
                # Same agent, intent unasserted or matching → preserve the
                # pending intent deterministically.
                return {
                    "workflow_status": WorkflowStatus.ROUTED,
                    "workflow_step": step,
                    "detected_intent": (
                        as_intent(pending_intent) or cls.intent
                    ),
                    "selected_agent": pending_agent,
                }
            if cls.kind == "unsupported":
                return {
                    "workflow_status": WorkflowStatus.COMPLETED,
                    "workflow_step": step,
                    "detected_intent": detected,
                    "final_response": cls.response,
                    **clear_pending_update(),
                }
        elif pending and cls.kind == "clarify":
            # Pending context without a routable target — keep it and
            # refresh only the question; never erase on ambiguity.
            return {
                "workflow_status": WorkflowStatus.AWAITING_CLARIFICATION,
                "workflow_step": step,
                "detected_intent": detected,
                "pending_clarification_question": cls.question,
                "final_response": cls.question,
                **build_pending_update(state, question=cls.question),
            }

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
