"""Pending-operation context helpers (Phase 7.3 multi-turn fix).

``BankingState.pending_operation`` preserves an interrupted workflow
across clarification turns: original request, intent, target agent,
intended tool, arguments collected so far, missing arguments and the
last question asked.

Rules:
- Values are customer-provided business data only — never tokens,
  credentials, customer_id, user_id, role or reviewer_id.
- Checkpointed ``collected_args`` are NEVER trusted: consumers must
  merge them with newly extracted arguments and re-run deterministic
  validation + entity resolution before any tool call.
- ``original_request`` is captured once (first clarification) and then
  preserved — later turns never overwrite it.
"""

from __future__ import annotations

from typing import Any

from app.agents.state import BankingState

# Marker used by ConversationChatService when composing clarification
# context — unwrapped here to recover the raw customer text.
_COMPOSED_MARKER = "Customer reply:"


def intent_value(intent: Any) -> str | None:
    """Normalize AgentIntent/str/None to its string value."""
    if intent is None:
        return None
    return str(getattr(intent, "value", intent))


def as_intent(value: Any):
    """Best-effort AgentIntent coercion; returns None when not mappable."""
    if value is None:
        return None
    from app.agents.state import AgentIntent

    try:
        return AgentIntent(str(getattr(value, "value", value)).strip().upper())
    except (ValueError, AttributeError):
        return None


def _raw_request_text(state: BankingState) -> str:
    """Extract the raw customer text, unwrapping composed context."""
    request = (state.get("user_request") or "").strip()
    if _COMPOSED_MARKER in request:
        # Format: "...\nCustomer reply: <text>" — keep only the reply.
        return request.rsplit(_COMPOSED_MARKER, 1)[1].strip()
    return request


def get_pending_operation(state: BankingState) -> dict[str, Any]:
    """Return the checkpointed pending operation dict (or {})."""
    pending = state.get("pending_operation")
    return pending if isinstance(pending, dict) else {}


def build_pending_update(
    state: BankingState,
    *,
    intent: Any = None,
    target_agent: str | None = None,
    tool_name: str | None = None,
    collected_args: dict | None = None,
    missing_args: list[str] | None = None,
    question: str | None = None,
) -> dict[str, Any]:
    """Build a state update preserving/merging the pending operation.

    Existing fields win when the caller passes None — a clarification
    update only overwrites what it explicitly knows. ``original_request``
    is write-once.
    """
    existing = get_pending_operation(state)
    update: dict[str, Any] = {
        "intent": (
            intent_value(intent)
            or existing.get("intent")
            or intent_value(state.get("detected_intent"))
        ),
        "target_agent": (
            target_agent
            or existing.get("target_agent")
            or state.get("selected_agent")
        ),
        "tool_name": (
            tool_name if tool_name is not None else existing.get("tool_name")
        ),
        "collected_args": (
            dict(collected_args)
            if collected_args is not None
            else dict(existing.get("collected_args") or {})
        ),
        "missing_args": (
            list(missing_args)
            if missing_args is not None
            else list(existing.get("missing_args") or [])
        ),
        "question": (
            question
            or existing.get("question")
            or state.get("pending_clarification_question")
        ),
        "original_request": (
            existing.get("original_request") or _raw_request_text(state)
        ),
    }
    return {"pending_operation": update}


def clear_pending_update() -> dict[str, Any]:
    """State update that erases the pending operation (terminal/topic change)."""
    return {"pending_operation": None}
