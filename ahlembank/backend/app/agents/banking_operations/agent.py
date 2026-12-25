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
import uuid
from typing import Any

from app.agents.auth import require_customer_agent_context
from app.agents.banking_operations.prompts import (
    PLAN_SYSTEM,
    SYNTH_SYSTEM,
    build_plan_user_prompt,
    build_synth_user_prompt,
)
from app.agents.banking_operations.tools import (
    TOOL_ARG_SPECS,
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

        # --- 2. Resolve public beneficiary references, then validate ---
        tool_name = str(plan.get("tool_name") or "").strip()
        arguments, early, lookup_results = (
            await self._resolve_entity_references(
                state, tool_name, plan.get("arguments")
            )
        )
        if early is not None:
            return early
        try:
            arguments = validate_tool_call(tool_name, arguments)
        except MissingToolArguments as exc:
            labels = friendly_missing_labels(exc.tool_name, exc.missing)
            return _clarify(
                state,
                f"To do that I need the {labels}. Could you provide it?",
                tool_results=lookup_results,
            )
        except (ValidationError, AppException) as exc:
            return _failed(
                state, _safe_message(exc), tool_results=lookup_results
            )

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
            "tool_results": [*lookup_results, result],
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

    async def _resolve_entity_references(
        self,
        state: BankingState,
        tool_name: str,
        raw_arguments: Any,
    ) -> tuple[Any, dict[str, Any] | None, list[Any]]:
        """Resolve public entity references to internal UUIDs.

        Customers refer to beneficiaries by name/account number and to
        accounts by account number; the write tools require internal
        UUIDs. When a uuid-typed reference argument is not itself a
        UUID, look it up via the matching read-only catalog tool
        (``get_beneficiaries`` / ``get_accounts``). The MCP server scopes
        results to the JWT-authenticated customer; identity fields are
        never taken from the LLM.

        Returns ``(arguments, early_response, lookup_results)`` — same
        contract as the Account Intelligence resolver.
        """
        if not isinstance(raw_arguments, dict):
            return raw_arguments, None, []
        arg_specs = {a.name: a for a in TOOL_ARG_SPECS.get(tool_name, ())}
        resolved = dict(raw_arguments)
        lookup_results: list[Any] = []

        for arg_name, lookup_tool, matcher, entity in _REFERENCE_LOOKUPS:
            spec = arg_specs.get(arg_name)
            if spec is None or spec.kind != "uuid":
                continue
            value = resolved.get(arg_name)
            if value in (None, ""):
                continue
            try:
                uuid.UUID(str(value).strip())
            except (ValueError, AttributeError, TypeError):
                pass
            else:
                continue  # already an internal UUID — no lookup needed

            lookup = await self._adapter.invoke(lookup_tool, {})
            lookup_results.append(lookup)
            if lookup.is_error:
                return None, _failed(
                    state,
                    f"I couldn't retrieve your {entity}s to resolve "
                    "that reference. Please try again.",
                    tool_results=lookup_results,
                ), lookup_results

            matches = matcher(lookup, value)
            if not matches:
                return None, _clarify(
                    state,
                    f"I couldn't find a {entity} matching \"{value}\". "
                    "Please check the reference or ask me to list your "
                    f"{entity}s.",
                    tool_results=lookup_results,
                ), lookup_results
            if len(matches) > 1:
                return None, _clarify(
                    state,
                    f"More than one of your {entity}s matches that "
                    "reference. Please specify it more precisely.",
                    tool_results=lookup_results,
                ), lookup_results

            resolved[arg_name] = matches[0]

        return resolved, None, lookup_results


def _match_beneficiaries(lookup, reference: Any) -> list[str]:
    """Exact case-insensitive name/account_number matches → UUIDs."""
    structured = (lookup.raw or {}).get("structured") or {}
    items = structured.get("items")
    if not isinstance(items, list):
        return []
    wanted = str(reference).strip().upper()
    ids = [
        str(item["id"])
        for item in items
        if isinstance(item, dict)
        and item.get("id") is not None
        and wanted
        in {
            str(item.get("name") or "").strip().upper(),
            str(item.get("account_number") or "").strip().upper(),
        }
    ]
    return list(dict.fromkeys(ids))


def _match_account_numbers(lookup, reference: Any) -> list[str]:
    """Exact case-insensitive account_number matches → UUIDs."""
    structured = (lookup.raw or {}).get("structured") or {}
    items = structured.get("items")
    if not isinstance(items, list):
        return []
    wanted = str(reference).strip().upper()
    ids = [
        str(item["id"])
        for item in items
        if isinstance(item, dict)
        and item.get("id") is not None
        and str(item.get("account_number") or "").strip().upper() == wanted
    ]
    return list(dict.fromkeys(ids))


def _match_cards(lookup, reference: Any) -> list[str]:
    """Match a card by its last-4 digits or full masked number → UUIDs.

    Accepted reference forms only:
    - exactly 4 digits (e.g. "4242") → last-4 match on masked_number;
    - a full masked number (e.g. "**** **** **** 4242") → normalized
      whitespace/case-insensitive equality.
    Anything else (phrases, partial numbers) never matches — no digits
    are extracted from free text.
    """
    structured = (lookup.raw or {}).get("structured") or {}
    items = structured.get("items")
    if not isinstance(items, list):
        return []
    ref = str(reference).strip()
    normalized_ref = "".join(ref.split()).lower()
    is_last4 = ref.isdigit() and len(ref) == 4
    if not is_last4 and not normalized_ref:
        return []
    ids = []
    for item in items:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        masked = str(item.get("masked_number") or "")
        masked_norm = "".join(masked.split()).lower()
        if (is_last4 and masked[-4:] == ref) or masked_norm == normalized_ref:
            ids.append(str(item["id"]))
    return list(dict.fromkeys(ids))


# (argument name, lookup tool, matcher, entity label for messages)
_REFERENCE_LOOKUPS = (
    ("beneficiary_id", "get_beneficiaries", _match_beneficiaries,
     "beneficiary"),
    ("source_account_id", "get_accounts", _match_account_numbers,
     "account"),
    ("card_id", "get_cards", _match_cards, "card"),
)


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


def _clarify(
    state: BankingState,
    question: str,
    tool_results: list[Any] | None = None,
) -> dict[str, Any]:
    update: dict[str, Any] = {
        "workflow_status": WorkflowStatus.AWAITING_CLARIFICATION,
        "workflow_step": (state.get("workflow_step") or 0) + 1,
        "pending_clarification_question": question,
        "final_response": question,
    }
    if tool_results:
        update["tool_results"] = tool_results
    return update


def _failed(
    state: BankingState,
    safe_message: str,
    tool_results: list[Any] | None = None,
) -> dict[str, Any]:
    update: dict[str, Any] = {
        "workflow_status": WorkflowStatus.FAILED,
        "workflow_step": (state.get("workflow_step") or 0) + 1,
        "error_info": {"code": "AGENT_ERROR"},
        "last_tool_error": safe_message,
        "final_response": (
            "I'm sorry, I couldn't complete that operation. "
            "Please try again or check the details provided."
        ),
    }
    if tool_results:
        update["tool_results"] = tool_results
    return update


def _safe_message(exc: Exception) -> str:
    message = getattr(exc, "message", None) or str(exc)
    return str(message)[:200]
