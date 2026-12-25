"""Deterministic MCP tool catalog for agent workflows (Phase 6.3).

Single source of truth for which Banking MCP Server tools agents may invoke,
split by trust category:

- ACCOUNT_INTELLIGENCE — read-only retrieval/analysis tools.
- BANKING_OPERATIONS — customer-initiated mutations that still require
  backend business-rule enforcement (ownership, state machines, admin
  approval where applicable).

Deliberately ABSENT (never exposed to agents):
- ``confirm_transfer`` / ``execute_transfer`` — no such MCP tool exists;
  transfer confirmation is a deterministic backend boundary (Phase 6.1
  workflow design), not an MCP capability.
- Any admin approval/rejection tool (``approve_*``, ``reject_*``).
- ``mcp_ping`` — server health check, not a banking capability.

The catalog is an allowlist: a tool name not registered here cannot be
invoked through the agent adapter, regardless of what the MCP server exposes.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from app.core.exceptions import ForbiddenError, NotFoundError


class ToolCategory(str, enum.Enum):
    ACCOUNT_INTELLIGENCE = "account_intelligence"
    BANKING_OPERATIONS = "banking_operations"


@dataclass(frozen=True)
class McpToolSpec:
    """Static descriptor for one allowed MCP tool."""

    name: str
    category: ToolCategory
    description: str


_READ_ONLY = {
    "get_accounts": "List the customer's accounts.",
    "get_account_details": "Get details for one account.",
    "get_account_balance": "Get the balance of one account.",
    "get_transactions": "List transactions with optional filters.",
    "get_transaction_details": "Get details for one transaction.",
    "get_beneficiaries": "List the customer's beneficiaries.",
    "get_beneficiary_details": "Get details for one beneficiary.",
    "get_transfers": "List the customer's transfers.",
    "get_transfer_details": "Get details for one transfer.",
    "get_cards": "List the customer's cards.",
    "get_card_details": "Get details for one card.",
    "get_disputes": "List the customer's disputes.",
    "get_dispute_details": "Get details for one dispute.",
}

_WRITE = {
    "create_beneficiary": "Create a beneficiary record.",
    "delete_beneficiary": "Delete a beneficiary record.",
    "prepare_transfer": "Prepare a transfer (PENDING_CLIENT_CONFIRMATION).",
    "cancel_transfer": "Cancel an eligible pending transfer.",
    "request_card_action": "Request card BLOCK/UNBLOCK (admin approval).",
    "create_dispute": "Open a dispute on a completed transaction.",
}

# Names that must never resolve, even if a future MCP server exposes them.
FORBIDDEN_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "confirm_transfer",
        "execute_transfer",
        "approve_card_request",
        "reject_card_request",
        "approve_dispute",
        "reject_dispute",
        "approve_transfer",
        "reject_transfer",
        "mcp_ping",
    }
)

TOOL_CATALOG: dict[str, McpToolSpec] = {
    **{
        name: McpToolSpec(name, ToolCategory.ACCOUNT_INTELLIGENCE, desc)
        for name, desc in _READ_ONLY.items()
    },
    **{
        name: McpToolSpec(name, ToolCategory.BANKING_OPERATIONS, desc)
        for name, desc in _WRITE.items()
    },
}

READ_ONLY_TOOL_NAMES: frozenset[str] = frozenset(_READ_ONLY)
WRITE_TOOL_NAMES: frozenset[str] = frozenset(_WRITE)


def get_tool_spec(name: str) -> McpToolSpec:
    """Resolve a tool name to its spec; fails closed on anything else."""
    if name in FORBIDDEN_TOOL_NAMES:
        raise ForbiddenError(f"Tool '{name}' is not available to agents.")
    spec = TOOL_CATALOG.get(name)
    if spec is None:
        raise NotFoundError(f"Unknown MCP tool '{name}'.")
    return spec


def tools_for_category(category: ToolCategory) -> tuple[McpToolSpec, ...]:
    """Return all catalog specs in a category (deterministic order)."""
    return tuple(
        spec
        for spec in TOOL_CATALOG.values()
        if spec.category == category
    )


def is_allowed(name: str) -> bool:
    return name in TOOL_CATALOG
