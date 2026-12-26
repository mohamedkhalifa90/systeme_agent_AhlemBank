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
from app.agents.diag import log_stage, mask_value, prompt_digest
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
from app.agents.pending_operation import (
    build_pending_update,
    clear_pending_update,
    get_pending_operation,
)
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
        plan_user = build_plan_user_prompt(user_request)
        log_stage(
            "BANKING_PLAN_REQUEST",
            plan_system_sha=prompt_digest(PLAN_SYSTEM)["sha"],
            plan_system_has_partial_args_instruction=(
                "already supplied" in PLAN_SYSTEM
            ),
            user_prompt=prompt_digest(plan_user),
        )
        try:
            plan = await self._llm.complete_json(
                system=PLAN_SYSTEM, user=plan_user
            )
        except LLMError as exc:
            return _failed(state, exc.message)

        action = str(plan.get("action") or "").strip().lower()
        log_stage(
            "BANKING_PLAN_RESPONSE",
            action=action,
            tool_name=plan.get("tool_name"),
            arguments=mask_value(plan.get("arguments")),
            clarification_question=mask_value(
                plan.get("clarification_question")
            ),
            response=mask_value(plan.get("response")),
            raw_plan_keys=sorted(plan.keys()),
        )

        if action == "clarify":
            question = str(plan.get("clarification_question") or "").strip()
            return {
                **_clarify(
                    state,
                    question
                    or "Could you provide a bit more detail about the operation?",
                ),
                **_pending_for_plan(state, plan),
            }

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
                **clear_pending_update(),
            }

        # --- 2. Resolve public beneficiary references, then validate ---
        tool_name = str(plan.get("tool_name") or "").strip()
        raw_arguments = _merge_pending_args(
            state, tool_name, plan.get("arguments")
        )
        log_stage(
            "ARGUMENT_MERGE",
            tool_name=tool_name,
            merged_arguments=mask_value(raw_arguments),
        )
        resolved_arguments, early, lookup_results = (
            await self._resolve_entity_references(
                state, tool_name, raw_arguments
            )
        )
        if early is not None:
            # Pre-invocation stop (lookup error / unresolvable reference):
            # preserve collected progress for the next turn.
            early.update(
                _pending_for_args(
                    state, tool_name, raw_arguments,
                    question=early.get("pending_clarification_question")
                    or early.get("final_response"),
                )
            )
            return early
        try:
            arguments = validate_tool_call(tool_name, resolved_arguments)
            log_stage(
                "TOOL_VALIDATION",
                tool_name=tool_name,
                valid=True,
                validated_arguments=mask_value(arguments),
            )
        except MissingToolArguments as exc:
            log_stage(
                "TOOL_VALIDATION",
                tool_name=tool_name,
                valid=False,
                missing=exc.missing,
                resolved_arguments=mask_value(resolved_arguments),
            )
            labels = friendly_missing_labels(exc.tool_name, exc.missing)
            question = (
                f"To do that I need the {labels}. Could you provide it?"
            )
            return {
                **_clarify(state, question, tool_results=lookup_results),
                **_pending_for_args(
                    state, tool_name, raw_arguments,
                    missing_args=exc.missing, question=question,
                ),
            }
        except (ValidationError, AppException) as exc:
            failed = _failed(
                state, _safe_message(exc), tool_results=lookup_results
            )
            failed.update(_pending_for_args(state, tool_name, raw_arguments))
            return failed

        # --- 3. Invoke through the MCP adapter (request-scoped JWT) ---
        try:
            result = await self._adapter.invoke(tool_name, arguments)
        except McpClientError as exc:
            failed = _failed(state, _safe_message(exc))
            failed.update(_pending_for_args(state, tool_name, raw_arguments))
            return failed
        except AppException as exc:
            failed = _failed(state, _safe_message(exc))
            failed.update(_pending_for_args(state, tool_name, raw_arguments))
            return failed

        update: dict[str, Any] = {
            "workflow_status": WorkflowStatus.COMPLETED
            if not result.is_error
            else WorkflowStatus.FAILED,
            "workflow_step": (state.get("workflow_step") or 0) + 1,
            "tool_results": [*lookup_results, result],
            # The operation reached the backend — the pending
            # clarification context is resolved either way.
            **clear_pending_update(),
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


def _spec_arg_names(tool_name: str) -> frozenset[str]:
    return frozenset(a.name for a in TOOL_ARG_SPECS.get(tool_name, ()))


def _filter_spec_args(tool_name: str, raw: Any) -> dict[str, Any]:
    """Keep only declared spec args — checkpointed/LLM junk never merges."""
    if not isinstance(raw, dict):
        return {}
    names = _spec_arg_names(tool_name)
    return {k: v for k, v in raw.items() if k in names and v not in (None, "")}


def _merge_pending_args(
    state: BankingState, tool_name: str, raw_arguments: Any
) -> Any:
    """Merge checkpointed collected_args with newly planned arguments.

    Only merges when the pending operation has no concrete tool yet
    (``tool_name`` None — e.g. a clarify plan that omitted it) or targets
    the SAME tool — a different concrete tool_name is a topic change and
    starts clean (the stale pending is cleared on the terminal update).
    New non-empty arguments override previous ones; empty values never
    erase collected data. The merged result still goes through entity
    resolution + validate_tool_call — checkpointed values are never
    trusted.
    """
    pending = get_pending_operation(state)
    pending_tool = pending.get("tool_name")
    collected = _filter_spec_args(tool_name, pending.get("collected_args"))
    if (
        (pending_tool is not None and pending_tool != tool_name)
        or not pending.get("collected_args")
    ):
        log_stage(
            "PENDING_OPERATION_UPDATE",
            merge_skipped=True,
            pending_tool=pending_tool,
            planned_tool=tool_name,
            collected_args=mask_value(collected),
        )
        return raw_arguments
    merged = dict(collected)
    if not isinstance(raw_arguments, dict):
        # Malformed plan args keep the strict path — validation rejects.
        log_stage(
            "PENDING_OPERATION_UPDATE",
            merge_skipped=True,
            reason="malformed_plan_arguments",
            pending_tool=pending_tool,
            planned_tool=tool_name,
        )
        return raw_arguments
    # Fresh non-empty values win; empty/None never erase collected data.
    # Unknown keys are preserved so validate_tool_call still rejects them.
    for key, value in raw_arguments.items():
        if value not in (None, ""):
            merged[key] = value
    log_stage(
        "PENDING_OPERATION_UPDATE",
        merge_skipped=False,
        pending_tool=pending_tool,
        planned_tool=tool_name,
        collected_args=mask_value(collected),
        fresh_arguments=mask_value(raw_arguments),
        merged_arguments=mask_value(merged),
    )
    return merged


def _pending_for_args(
    state: BankingState,
    tool_name: str,
    raw_arguments: Any,
    *,
    missing_args: list[str] | None = None,
    question: str | None = None,
) -> dict[str, Any]:
    """Pending-operation update for a tool_call that stopped early."""
    update = build_pending_update(
        state,
        intent=state.get("detected_intent"),
        target_agent="banking_operations",
        tool_name=tool_name or None,
        collected_args=_filter_spec_args(tool_name, raw_arguments),
        missing_args=missing_args,
        question=question,
    )
    log_stage(
        "PENDING_OPERATION_UPDATE",
        source="tool_call_early_stop",
        pending_operation=mask_value(update.get("pending_operation")),
        question=mask_value(question),
    )
    return update


def _pending_for_plan(state: BankingState, plan: dict) -> dict[str, Any]:
    """Pending-operation update for an LLM 'clarify' plan."""
    tool_name = str(plan.get("tool_name") or "").strip() or None
    args = plan.get("arguments") if isinstance(plan.get("arguments"), dict) else {}
    missing: list[str] | None = None
    if tool_name:
        specs = {a.name: a for a in TOOL_ARG_SPECS.get(tool_name, ())}
        missing = [
            name for name, spec in specs.items()
            if spec.required and args.get(name) in (None, "")
        ]
    update = build_pending_update(
        state,
        intent=state.get("detected_intent"),
        target_agent="banking_operations",
        tool_name=tool_name,
        collected_args=_filter_spec_args(tool_name, args),
        missing_args=missing,
        question=str(plan.get("clarification_question") or "").strip() or None,
    )
    log_stage(
        "PENDING_OPERATION_UPDATE",
        source="clarify_plan",
        pending_operation=mask_value(update.get("pending_operation")),
    )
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
