"""Account Intelligence Agent (Phase 6.4).

Read-only specialist: answers questions about accounts, balances,
transactions, beneficiaries, transfers, cards, and disputes.

Pipeline per invocation:
    plan (LLM, advisory) → deterministic tool/arg validation →
    AgentMcpToolAdapter (request-scoped JWT) → synthesize (LLM)

Security invariants:
- Only ACCOUNT_INTELLIGENCE catalog tools can run; write tools rejected.
- Identity comes exclusively from AgentAuthContext — never from the LLM.
- Tokens never enter state, prompts, arguments, logs, or exceptions.
- LLM output is untrusted: tool name, arguments, and action are all
  re-validated in code before any MCP call.
- Failures produce honest state updates — no fabricated answers.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.agents.account_intelligence.prompts import (
    PLAN_SYSTEM,
    SYNTH_SYSTEM,
    build_plan_user_prompt,
    build_synth_user_prompt,
    pagination_note,
)
from app.agents.account_intelligence.tools import (
    MissingToolArguments,
    friendly_missing_labels,
    validate_tool_call,
)
from app.agents.auth import require_customer_agent_context
from app.agents.llm import LLMError
from app.agents.mcp_adapter import AgentMcpToolAdapter
from app.agents.state import BankingState, ToolResult, WorkflowStatus
from app.core.exceptions import AppException, ValidationError
from app.mcp.client import McpClientError

logger = logging.getLogger(__name__)

_MAX_PAYLOAD_CHARS = 12000


class AccountIntelligenceAgent:
    """Read-only banking Q&A agent over the MCP adapter + Groq LLM."""

    def __init__(self, llm: Any, adapter: AgentMcpToolAdapter) -> None:
        self._llm = llm
        self._adapter = adapter

    async def run(self, state: BankingState) -> dict[str, Any]:
        """Execute one agent pass; returns a BankingState partial update."""
        # Hard gate first — fail closed before touching LLM or MCP.
        require_customer_agent_context()

        user_request = _extract_user_request(state)
        if not user_request:
            return _clarify(
                state,
                "Could you tell me what you'd like to know about your "
                "accounts, transactions, beneficiaries, transfers, cards, "
                "or disputes?",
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
                or "Could you provide a bit more detail about what you need?",
            )

        if action == "decline" or action not in ("tool_call", "clarify"):
            response = str(plan.get("response") or "").strip()
            return {
                "workflow_status": WorkflowStatus.COMPLETED,
                "workflow_step": (state.get("workflow_step") or 0) + 1,
                "final_response": response
                or (
                    "I can only help with read-only questions about your "
                    "accounts, balances, transactions, beneficiaries, "
                    "transfers, cards, and disputes."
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
                f"To look that up I need your {labels}. Could you provide it?",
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

        tool_results = [result]

        if result.is_error:
            return {
                "workflow_status": WorkflowStatus.FAILED,
                "workflow_step": (state.get("workflow_step") or 0) + 1,
                "tool_results": tool_results,
                "last_tool_error": result.summary,
                "error_info": {"code": "TOOL_ERROR", "tool": tool_name},
                "final_response": (
                    "I couldn't retrieve that information right now. "
                    f"{result.summary}".strip()
                ),
            }

        # --- 4. Synthesize customer-facing answer (LLM, data-bound) ---
        payload_json = json.dumps(
            result.raw or {}, ensure_ascii=False, default=str
        )
        if len(payload_json) > _MAX_PAYLOAD_CHARS:
            payload_json = payload_json[:_MAX_PAYLOAD_CHARS] + "…[truncated]"
        note = pagination_note((result.raw or {}).get("structured") or {})
        try:
            answer = await self._llm.complete(
                system=SYNTH_SYSTEM,
                user=build_synth_user_prompt(
                    user_request, tool_name, payload_json, note
                ),
                max_tokens=800,
            )
        except LLMError as exc:
            # Fall back to an honest minimal response — never fabricate.
            return {
                "workflow_status": WorkflowStatus.COMPLETED,
                "workflow_step": (state.get("workflow_step") or 0) + 1,
                "tool_results": tool_results,
                "final_response": (
                    "I retrieved your information but couldn't compose a "
                    "summary. Please try again."
                ),
                "error_info": {"code": "SYNTH_LLM_ERROR"},
            }

        return {
            "workflow_status": WorkflowStatus.COMPLETED,
            "workflow_step": (state.get("workflow_step") or 0) + 1,
            "tool_results": tool_results,
            "final_response": answer.strip(),
        }


def _extract_user_request(state: BankingState) -> str:
    """Latest customer text: state field first, else last human message."""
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
            "I'm sorry, I couldn't complete that request right now. "
            "Please try again later."
        ),
    }


def _safe_message(exc: Exception) -> str:
    """Extract a customer-safe message without internals."""
    message = getattr(exc, "message", None) or str(exc)
    return str(message)[:200]
