"""Shared LangGraph orchestration state for AhlemBank agents (Phase 6.2).

BankingState is ORCHESTRATION state only — never business truth. Business
data lives in PostgreSQL and is re-fetched through MCP tools; checkpoints
store references and conversation context.

SECURITY: no access tokens, refresh tokens, passwords, DB sessions, or raw
credentials may appear in this state. AgentAuthContext (app.agents.auth)
carries the token at runtime only. assert_state_safe() enforces the denylist.
"""

from __future__ import annotations

import enum
import uuid
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field


class AgentIntent(str, enum.Enum):
    """Coarse intent taxonomy — populated by the Coordinator in Phase 6.3+."""

    ACCOUNT_QUERY = "ACCOUNT_QUERY"
    TRANSACTION_QUERY = "TRANSACTION_QUERY"
    TRANSFER_PREPARE = "TRANSFER_PREPARE"
    TRANSFER_CANCEL = "TRANSFER_CANCEL"
    BENEFICIARY_MANAGE = "BENEFICIARY_MANAGE"
    CARD_ACTION = "CARD_ACTION"
    DISPUTE_CREATE = "DISPUTE_CREATE"
    GENERAL = "GENERAL"
    CLARIFY = "CLARIFY"


class WorkflowStatus(str, enum.Enum):
    """Orchestration lifecycle — distinct from any banking entity status."""

    INTAKE = "INTAKE"
    CLASSIFYING = "CLASSIFYING"
    ROUTED = "ROUTED"
    IN_PROGRESS = "IN_PROGRESS"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    AWAITING_CLARIFICATION = "AWAITING_CLARIFICATION"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class ToolResult(BaseModel):
    """Safe summary of one MCP tool invocation.

    ``raw`` holds the MCP result payload (already schema-safe: masked cards,
    no credentials). ``data_ref`` is an entity ID or digest — details are
    re-fetched from PostgreSQL via MCP rather than trusted from state.
    """

    tool_name: str
    is_error: bool = False
    summary: str = ""
    data_ref: str | None = None
    raw: dict | None = None


class BankingState(TypedDict, total=False):
    """LangGraph state schema — orchestration only, checkpoint-safe."""

    # --- conversation ---
    messages: Annotated[list[BaseMessage], add_messages]
    user_request: str
    detected_intent: AgentIntent | None
    intent_confidence: float | None
    selected_agent: (
        Literal["account_intelligence", "banking_operations", "coordinator"] | None
    )

    # --- workflow ---
    workflow_status: WorkflowStatus
    workflow_step: int
    pending_interrupt: dict | None
    pending_clarification_question: str | None
    # Pending multi-turn operation context (Phase 7.3 fix): preserves the
    # original request, intent, target agent, intended tool, arguments
    # collected so far, missing arguments and the last question across
    # clarification turns. Contains ONLY customer-provided business data
    # (account numbers, names, amounts) — never tokens or credentials.
    # Checkpointed arguments are NEVER trusted: they are merged then
    # re-validated and re-resolved deterministically before any tool call.
    pending_operation: dict | None

    # --- tool results ---
    tool_results: Annotated[list[ToolResult], lambda a, b: a + b]
    last_tool_error: str | None

    # --- business references (IDs/snapshots only — never secrets) ---
    pending_transfer_id: str | None
    pending_transfer_snapshot: dict | None
    affected_entity_id: str | None

    # --- output ---
    final_response: str | None
    error_info: dict | None


# Keys that must never appear anywhere in checkpointed state.
SENSITIVE_STATE_KEYS: frozenset[str] = frozenset(
    {
        "access_token",
        "refresh_token",
        "token",
        "id_token",
        "password",
        "password_hash",
        "secret",
        "jwt",
        "authorization",
        "session",
        "db_session",
    }
)


def assert_state_safe(state: dict) -> None:
    """Raise ValueError if any sensitive key appears in state (recursive).

    Called before checkpoint writes / in tests to prove tokens and
    credentials can never be persisted.
    """
    def _walk(obj: object, path: str) -> None:
        if isinstance(obj, dict):
            for key, value in obj.items():
                k = str(key).lower()
                if k in SENSITIVE_STATE_KEYS:
                    raise ValueError(
                        f"Sensitive key '{key}' must not appear in graph state ({path})."
                    )
                _walk(value, f"{path}.{key}")
        elif isinstance(obj, (list, tuple)):
            for i, item in enumerate(obj):
                _walk(item, f"{path}[{i}]")

    _walk(state, "state")
