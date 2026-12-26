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
import uuid
from typing import Any

from app.agents.account_intelligence.prompts import (
    PLAN_SYSTEM,
    SYNTH_SYSTEM,
    build_plan_user_prompt,
    build_synth_user_prompt,
    pagination_note,
)
from app.agents.account_intelligence.tools import (
    TOOL_ARG_SPECS,
    MissingToolArguments,
    friendly_missing_labels,
    validate_tool_call,
)
from app.agents.auth import require_customer_agent_context
from app.agents.llm import LLMError
from app.agents.mcp_adapter import AgentMcpToolAdapter
from app.agents.state import BankingState, ToolResult, WorkflowStatus
from app.banking.transfers.models import TransferStatus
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

        # --- 2. Resolve public account numbers, then validate deterministically ---
        tool_name = str(plan.get("tool_name") or "").strip()
        arguments, early, lookup_results = (
            await self._resolve_account_references(
                state, tool_name, plan.get("arguments")
            )
        )
        if early is not None:
            return early
        arguments, early, lookup_results = (
            await self._resolve_transfer_references(
                state, tool_name, arguments, lookup_results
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
                f"To look that up I need your {labels}. Could you provide it?",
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

        tool_results = [*lookup_results, result]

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

    async def _resolve_account_references(
        self,
        state: BankingState,
        tool_name: str,
        raw_arguments: Any,
    ) -> tuple[Any, dict[str, Any] | None, list[ToolResult]]:
        """Resolve public account numbers to internal UUIDs when needed.

        Customers reference accounts by ``account_number``; the detail
        tools require the internal ``id`` UUID. When a uuid-typed
        ``account_id`` argument is not itself a UUID, look the supplied
        reference up via the read-only ``get_accounts`` tool. The MCP
        server scopes results to the JWT-authenticated customer, so
        cross-customer accounts are unreachable; identity fields are
        never taken from the LLM.

        Returns ``(arguments, early_response, lookup_results)``:
        - ``early_response`` set → return it immediately; it already
          carries ``lookup_results`` in ``tool_results``.
        - otherwise ``arguments`` is the dict to hand to
          ``validate_tool_call`` (unchanged or UUID-substituted) and
          ``lookup_results`` holds any get_accounts ToolResult to merge
          into the final state's tool_results.
        """
        if not isinstance(raw_arguments, dict):
            return raw_arguments, None, []
        arg_specs = {a.name: a for a in TOOL_ARG_SPECS.get(tool_name, ())}
        spec = arg_specs.get("account_id")
        if spec is None or spec.kind != "uuid":
            return raw_arguments, None, []
        value = raw_arguments.get("account_id")
        if value in (None, ""):
            return raw_arguments, None, []
        try:
            uuid.UUID(str(value).strip())
        except (ValueError, AttributeError, TypeError):
            pass
        else:
            return raw_arguments, None, []  # already an internal UUID

        lookup = await self._adapter.invoke("get_accounts", {})
        lookup_results = [lookup]
        if lookup.is_error:
            return None, _failed(
                state,
                "I couldn't retrieve your accounts to resolve that "
                "account reference. Please try again.",
                tool_results=lookup_results,
            ), lookup_results

        matches = _match_account_numbers(lookup, value)
        if not matches:
            return None, _clarify(
                state,
                f"I couldn't find an account numbered {value}. Please "
                "check the number or ask me to list your accounts.",
                tool_results=lookup_results,
            ), lookup_results
        if len(matches) > 1:
            return None, _clarify(
                state,
                "More than one of your accounts matches that reference. "
                "Please specify the account more precisely.",
                tool_results=lookup_results,
            ), lookup_results

        resolved = dict(raw_arguments)
        resolved["account_id"] = matches[0]
        return resolved, None, lookup_results

    async def _resolve_transfer_references(
        self,
        state: BankingState,
        tool_name: str,
        raw_arguments: Any,
        prior_results: list[ToolResult],
    ) -> tuple[Any, dict[str, Any] | None, list[ToolResult]]:
        """Resolve natural-language transfer references to a UUID.

        Customers say "my last transfer", "the transfer I just prepared",
        "my pending transfer" — none carry a UUID. When the planner
        proposes ``get_transfer_details`` with a non-UUID ``transfer_id``,
        look the customer's own transfers up via the read-only
        ``get_transfers`` tool (JWT-scoped — never customer-supplied) and
        resolve deterministically:

        - pending-confirmation wording → status-filtered listing;
        - latest/most-recent wording → first item (the repository orders
          ``created_at DESC, id DESC`` deterministically);
        - exactly one match → resolved regardless of wording;
        - zero match or genuine ambiguity → clarify, never guess.

        Returns ``(arguments, early_response, lookup_results)`` with the
        same contract as ``_resolve_account_references``; the third value
        includes ``prior_results`` so earlier lookups stay in tool_results.
        """
        prior = list(prior_results or [])
        if tool_name != "get_transfer_details" or not isinstance(
            raw_arguments, dict
        ):
            return raw_arguments, None, prior
        value = raw_arguments.get("transfer_id")
        if value in (None, ""):
            return raw_arguments, None, prior
        try:
            uuid.UUID(str(value).strip())
        except (ValueError, AttributeError, TypeError):
            pass
        else:
            return raw_arguments, None, prior  # already an internal UUID

        haystack = (
            f"{value} {_extract_user_request(state)}"
        ).lower()
        want_pending = any(t in haystack for t in _PENDING_REF_TOKENS)
        want_latest = any(t in haystack for t in _LATEST_REF_TOKENS)

        lookup_args: dict[str, Any] = {}
        if want_pending:
            lookup_args["status"] = TransferStatus.PENDING_CLIENT_CONFIRMATION.value
        lookup = await self._adapter.invoke("get_transfers", lookup_args)
        lookups = [*prior, lookup]
        if lookup.is_error:
            return None, _failed(
                state,
                "I couldn't retrieve your transfers to resolve that "
                "reference. Please try again.",
                tool_results=lookups,
            ), lookups

        items = _transfer_items(lookup)
        if not items:
            return None, _clarify(
                state,
                "I couldn't find a transfer matching that description. "
                "Please check the reference or ask me to list your "
                "transfers.",
                tool_results=lookups,
            ), lookups
        if len(items) == 1:
            chosen = items[0]
        elif want_latest:
            # Deterministic newest-first ordering from the repository.
            chosen = items[0]
        else:
            return None, _clarify(
                state,
                "I found several transfers matching that description. "
                "Could you be more specific — for example the most "
                "recent one, or one still pending confirmation?",
                tool_results=lookups,
            ), lookups

        resolved = dict(raw_arguments)
        resolved["transfer_id"] = str(chosen["id"])
        return resolved, None, lookups


_PENDING_REF_TOKENS = (
    "attente",
    "pending",
    "confirmation",
    "en cours",
)

_LATEST_REF_TOKENS = (
    "dernier",
    "dernière",
    "derniers",
    "dernieres",
    "latest",
    "last",
    "précédent",
    "précédente",
    "precedent",
    "previous",
    "recent",
    "vient de",
    "just prepared",
)


def _transfer_items(lookup: ToolResult) -> list[dict[str, Any]]:
    """Transfer item dicts from a get_transfers ToolResult."""
    structured = (lookup.raw or {}).get("structured") or {}
    items = structured.get("items")
    if not isinstance(items, list):
        return []
    return [
        item
        for item in items
        if isinstance(item, dict) and item.get("id") is not None
    ]


def _match_account_numbers(lookup: ToolResult, account_ref: Any) -> list[str]:
    """Exact case-insensitive account_number matches → internal UUIDs."""
    structured = (lookup.raw or {}).get("structured") or {}
    items = structured.get("items")
    if not isinstance(items, list):
        return []
    wanted = str(account_ref).strip().upper()
    ids = [
        str(item["id"])
        for item in items
        if isinstance(item, dict)
        and str(item.get("account_number") or "").strip().upper() == wanted
        and item.get("id") is not None
    ]
    return list(dict.fromkeys(ids))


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


def _clarify(
    state: BankingState,
    question: str,
    tool_results: list[ToolResult] | None = None,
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
    tool_results: list[ToolResult] | None = None,
) -> dict[str, Any]:
    update: dict[str, Any] = {
        "workflow_status": WorkflowStatus.FAILED,
        "workflow_step": (state.get("workflow_step") or 0) + 1,
        "error_info": {"code": "AGENT_ERROR"},
        "last_tool_error": safe_message,
        "final_response": (
            "I'm sorry, I couldn't complete that request right now. "
            "Please try again later."
        ),
    }
    if tool_results:
        update["tool_results"] = tool_results
    return update


def _safe_message(exc: Exception) -> str:
    """Extract a customer-safe message without internals."""
    message = getattr(exc, "message", None) or str(exc)
    return str(message)[:200]
