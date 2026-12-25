"""Deterministic intent classification validation (Phase 6.6).

The LLM proposes {action, intent, target_agent}; this module decides what
the graph actually does. The LLM can never select arbitrary nodes, tools,
or identities — only the two authorized subgraph names survive validation.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Any

from app.agents.state import AgentIntent

ALLOWED_TARGETS: frozenset[str] = frozenset(
    {"account_intelligence", "banking_operations"}
)

# Intents with an unambiguous specialist — used when the LLM omits
# target_agent. BENEFICIARY_MANAGE is deliberately absent (view vs mutate).
INTENT_AGENT: dict[AgentIntent, str] = {
    AgentIntent.ACCOUNT_QUERY: "account_intelligence",
    AgentIntent.TRANSACTION_QUERY: "account_intelligence",
    AgentIntent.TRANSFER_PREPARE: "banking_operations",
    AgentIntent.TRANSFER_CANCEL: "banking_operations",
    AgentIntent.CARD_ACTION: "banking_operations",
    AgentIntent.DISPUTE_CREATE: "banking_operations",
}

VALID_ACTIONS = frozenset({"route", "clarify", "unsupported"})


@dataclass(frozen=True)
class Classification:
    """Validated routing decision — the only thing the router trusts."""

    kind: str  # "route" | "clarify" | "unsupported" | "failed"
    target_agent: str | None = None
    intent: AgentIntent | None = None
    question: str | None = None
    response: str | None = None


def resolve_classification(plan: dict[str, Any]) -> Classification:
    """Validate raw LLM plan output into a safe Classification.

    Never raises on malformed content — returns kind="failed" so the
    caller can produce a controlled error state.
    """
    if not isinstance(plan, dict):
        return Classification(kind="failed")

    action = str(plan.get("action") or "").strip().lower()
    if action not in VALID_ACTIONS:
        return Classification(kind="failed")

    # --- validate intent (reject unknown values) ---
    raw_intent = plan.get("intent")
    intent: AgentIntent | None = None
    if raw_intent not in (None, ""):
        try:
            intent = AgentIntent(str(raw_intent).strip().upper())
        except ValueError:
            return Classification(kind="failed")

    if action == "clarify":
        question = str(plan.get("clarification_question") or "").strip()
        return Classification(
            kind="clarify",
            intent=intent,
            question=question
            or "Could you tell me a bit more about what you need?",
        )

    if action == "unsupported":
        response = str(plan.get("response") or "").strip()
        return Classification(
            kind="unsupported",
            intent=intent or AgentIntent.GENERAL,
            response=response
            or (
                "I'm sorry, I can only help with your accounts, "
                "transactions, beneficiaries, transfers, cards, and "
                "disputes."
            ),
        )

    # action == "route"
    target = str(plan.get("target_agent") or "").strip()
    if target not in ALLOWED_TARGETS:
        # Fall back to the unambiguous intent→agent mapping.
        mapped = INTENT_AGENT.get(intent) if intent else None
        if mapped is None:
            # Ambiguous intent without a valid route → ask, don't guess.
            if intent in (None, AgentIntent.GENERAL, AgentIntent.CLARIFY):
                return Classification(
                    kind="clarify",
                    intent=intent,
                    question=(
                        "Could you clarify whether you want information "
                        "about your banking, or would you like me to "
                        "perform an operation such as a transfer, "
                        "beneficiary change, card request, or dispute?"
                    ),
                )
            # Known-but-ambiguous intent (e.g. BENEFICIARY_MANAGE) with
            # no route → clarify rather than guess the subgraph.
            return Classification(
                kind="clarify",
                intent=intent,
                question=(
                    "Do you want to view your existing information, or "
                    "perform an action such as adding/removing a "
                    "beneficiary or preparing a transfer?"
                ),
            )
        target = mapped

    return Classification(kind="route", target_agent=target, intent=intent)
