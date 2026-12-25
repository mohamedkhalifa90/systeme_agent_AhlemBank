"""Banking Operations Agent (Phase 6.5).

Write-side specialist: beneficiary create/delete, transfer prepare/cancel,
card action requests, dispute creation — exclusively through the six
BANKING_OPERATIONS MCP tools via AgentMcpToolAdapter.

Pipeline per invocation:
    plan (LLM, advisory) → deterministic arg validation →
    AgentMcpToolAdapter (request-scoped JWT) → synthesize (LLM + safety notes)

Hard guarantees enforced in code, not prompts:
- Only BANKING_OPERATIONS catalog tools can run.
- prepare_transfer NEVER confirms/executes — no such tool exists and none
  is called; success state records the prepared transfer as a REFERENCE
  for the future confirmation workflow (Phase 6.1 design).
- Card actions and disputes are requests pending admin approval — the
  agent reports actual backend status only.
- Failures produce honest FAILED/clarify states — no fabricated success.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.agents.auth import require_customer_agent_context
from app.agents.banking_operations.prompts import (
    PLAN_SYSTEM,
    SYNTH_SYSTEM,
    build_plan_user_prompt,
    build_synth_user_prompt,
)
from app.agents.banking_operations.tools import (
    MissingToolArguments,
    friendly_missing_labels,
    validate_tool_call,
)
from app.agents.llm import LLMError
from app.agents.mcp_adapter import AgentMcpToolAdapter
from app.agents.state import BankingState, WorkflowStatus
from app.core.exceptions import AppException, ValidationError
from app.mcp.client import McpClientError

logger = logging.getLogger(__name__)

_MAX_PAYLOAD_CHARS = 12000


class BankingOperationsAgent:
    """Customer-initiated banking operations agent (write tools only)."""

    def __init__(self, llm: Any, adapter: AgentMcpToolAdapter) -> None:
        self._llm = llm
        self._adapter = adapter

    async def run(self, state: BankingState) -> dict[str, Any]:
        require_customer_agent_context()  # fail closed first

        user_request = _extract_user_request(state)
        if not user_request:
            return _clarify(
                state,
                "What would you like to do — add or remove a beneficiary, "
                "prepare or cancel a transfer, request a card block/unblock, "
                "or open a dispute?",
            )

        # --- 1. Plan (LLM proposes; code disposes) ---
        try:
            plan = await self._llm.complete_json(
                system=PLAN_SYSTEM, user=build_plan_user_prompt(user_request)
            )
        except LLMError as exc:
            return _failed(state, exc.message)

        action = str(plan.get("action") or "").strip().lower()

        if action == "clarify":
            question = str(plan.get("clarification_question") or "").strip()
            return _clarify(
                state,
                question
                or "Could you provide a bit more detail about the operation?",
            )

        if action == "decline" or action not in ("tool_call", "clarify"):
            response = str(plan.get("response") or "").strip()
            return {
                "workflow_status": WorkflowStatus.COMPLETED,
                "workflow_step": (state.get("workflow_step") or 0) + 1,
                "final_response": response
                or (
                    "I can help you add/remove beneficiaries, prepare or "
                    "cancel transfers, request card changes, or open "
                    "disputes. What would you like to do?"
                ),
            }

        # --- 2. Validate the proposed call deterministically ---
        tool_name = str(plan.get("tool_name") or "").strip()
        try:
            arguments = validate_tool_call(tool_name, plan.get("arguments"))
        except MissingToolArguments as exc:
            labels = friendly_missing_labels(exc.tool_name, exc.missing)
            return _clarify(
                state,
                f"To do that I need the {labels}. Could you provide it?",
            )
        except (ValidationError, AppException) as exc:
            return _failed(state, _safe_message(exc))

        # --- 3. Invoke through the MCP adapter (request-scoped JWT) ---
        try:
            result = await self._adapter.invoke(tool_name, arguments)
        except McpClientError as exc:
            return _failed(state, _safe_message(exc))
        except AppException as exc:
            return _failed(state, _safe_message(exc))

        update: dict[str, Any] = {
            "workflow_status": WorkflowStatus.COMPLETED
            if not result.is_error
            else WorkflowStatus.FAILED,
            "workflow_step": (state.get("workflow_step") or 0) + 1,
            "tool_results": [result],
        }

        if result.is_error:
            update["last_tool_error"] = result.summary
            update["error_info"] = {"code": "TOOL_ERROR", "tool": tool_name}
            update["final_response"] = (
                "I couldn't complete that operation. "
                f"{result.summary}".strip()
            )
            return update

        # Record the prepared transfer as a REFERENCE ONLY — confirmation
        # is a separate future workflow; nothing here executes anything.
        if tool_name == "prepare_transfer":
            update.update(_transfer_reference(result))

        # --- 4. Synthesize customer-facing confirmation ---
        payload_json = json.dumps(
            result.raw or {}, ensure_ascii=False, default=str
        )
        if len(payload_json) > _MAX_PAYLOAD_CHARS:
            payload_json = payload_json[:_MAX_PAYLOAD_CHARS] + "…[truncated]"
        try:
            answer = await self._llm.complete(
                system=SYNTH_SYSTEM,
                user=build_synth_user_prompt(user_request, tool_name, payload_json),
                max_tokens=800,
            )
        except LLMError:
            return {
                **update,
                "final_response": (
                    "The operation was submitted. Please check the result "
                    "in your banking app for the latest status."
                ),
                "error_info": {"code": "SYNTH_LLM_ERROR"},
            }

        update["final_response"] = answer.strip()
        return update


def _transfer_reference(result) -> dict[str, Any]:
    """Extract the pending-confirmation reference from a prepare result.

    Stores references only — never credentials. The snapshot contains
    EXACTLY the five fields ``TransferConfirmRequest`` echoes
    (confirmation_version, source_account_id, beneficiary_id, amount,
    currency) per the Phase 6.1 design. It is NOT authoritative: the
    future confirmation workflow must reload the persisted transfer and
    revalidate every field through ``confirm_and_execute_transfer``
    against PostgreSQL.

    Returns {} unless the backend reports PENDING_CLIENT_CONFIRMATION —
    a transfer in any other state gets no pending reference.
    """
    structured = (result.raw or {}).get("structured") or {}
    if not isinstance(structured, dict):
        return {}
    if structured.get("status") != "PENDING_CLIENT_CONFIRMATION":
        return {}
    transfer_id = structured.get("id") or structured.get("transfer_id")
    snapshot = {
        k: structured[k]
        for k in (
            "confirmation_version", "source_account_id",
            "beneficiary_id", "amount", "currency",
        )
        if k in structured
    }
    update: dict[str, Any] = {}
    if transfer_id:
        update["pending_transfer_id"] = str(transfer_id)
        update["affected_entity_id"] = str(transfer_id)
    if snapshot:
        update["pending_transfer_snapshot"] = snapshot
    return update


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


def _clarify(state: BankingState, question: str) -> dict[str, Any]:
    return {
        "workflow_status": WorkflowStatus.AWAITING_CLARIFICATION,
        "workflow_step": (state.get("workflow_step") or 0) + 1,
        "pending_clarification_question": question,
        "final_response": question,
    }


def _failed(state: BankingState, safe_message: str) -> dict[str, Any]:
    return {
        "workflow_status": WorkflowStatus.FAILED,
        "workflow_step": (state.get("workflow_step") or 0) + 1,
        "error_info": {"code": "AGENT_ERROR"},
        "last_tool_error": safe_message,
        "final_response": (
            "I'm sorry, I couldn't complete that operation. "
            "Please try again or check the details provided."
        ),
    }


def _safe_message(exc: Exception) -> str:
    message = getattr(exc, "message", None) or str(exc)
    return str(message)[:200]
