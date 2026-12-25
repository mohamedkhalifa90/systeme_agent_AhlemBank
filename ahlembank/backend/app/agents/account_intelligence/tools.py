"""Deterministic argument validation for Account Intelligence tools (6.4).

The LLM may PROPOSE a tool call; this module decides what actually runs.
Every argument is checked against the real MCP tool signature: unknown
filters rejected, required identifiers enforced, types coerced strictly
(UUIDs, enums, bounded ints, ISO datetimes). Missing required information
raises MissingToolArguments so the agent can ask the customer instead of
guessing.

Only ACCOUNT_INTELLIGENCE (read-only) catalog tools are valid here — write
tools are rejected even though they exist in the shared catalog.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.agents.mcp_tools import ToolCategory, get_tool_spec
from app.banking.disputes.models import DisputeStatus
from app.banking.transactions.models import TransactionStatus, TransactionType
from app.banking.transfers.models import TransferStatus
from app.core.exceptions import ForbiddenError, ValidationError


class MissingToolArguments(Exception):
    """Required tool arguments absent — agent should ask for clarification."""

    def __init__(self, tool_name: str, missing: list[str]) -> None:
        super().__init__(f"Missing arguments for {tool_name}: {missing}")
        self.tool_name = tool_name
        self.missing = missing


@dataclass(frozen=True)
class ArgSpec:
    name: str
    kind: str  # "uuid" | "enum" | "int" | "datetime"
    required: bool = False
    enum_values: frozenset[str] = field(default_factory=frozenset)
    minimum: int | None = None
    maximum: int | None = None
    label: str = ""


_U = "uuid"
_E = "enum"
_I = "int"
_D = "datetime"

_PAGE = ArgSpec("page", _I, minimum=1, label="page number")
_PAGE_SIZE = ArgSpec(
    "page_size", _I, minimum=1, maximum=100, label="page size"
)

TOOL_ARG_SPECS: dict[str, tuple[ArgSpec, ...]] = {
    "get_accounts": (),
    "get_account_details": (
        ArgSpec("account_id", _U, required=True, label="account number or id"),
    ),
    "get_account_balance": (
        ArgSpec("account_id", _U, required=True, label="account number or id"),
    ),
    "get_transactions": (
        ArgSpec("account_id", _U, label="account number or id"),
        ArgSpec("start_date", _D, label="start date"),
        ArgSpec("end_date", _D, label="end date"),
        ArgSpec(
            "transaction_type",
            _E,
            enum_values=frozenset(t.value for t in TransactionType),
            label="transaction type",
        ),
        ArgSpec(
            "transaction_status",
            _E,
            enum_values=frozenset(s.value for s in TransactionStatus),
            label="transaction status",
        ),
        _PAGE,
        _PAGE_SIZE,
    ),
    "get_transaction_details": (
        ArgSpec("transaction_id", _U, required=True, label="transaction"),
    ),
    "get_beneficiaries": (),
    "get_beneficiary_details": (
        ArgSpec("beneficiary_id", _U, required=True, label="beneficiary"),
    ),
    "get_transfers": (
        ArgSpec("source_account_id", _U, label="source account"),
        ArgSpec("beneficiary_id", _U, label="beneficiary"),
        ArgSpec(
            "status",
            _E,
            enum_values=frozenset(s.value for s in TransferStatus),
            label="transfer status",
        ),
        _PAGE,
        _PAGE_SIZE,
    ),
    "get_transfer_details": (
        ArgSpec("transfer_id", _U, required=True, label="transfer"),
    ),
    "get_cards": (),
    "get_card_details": (
        ArgSpec("card_id", _U, required=True, label="card"),
    ),
    "get_disputes": (
        ArgSpec("transaction_id", _U, label="transaction"),
        ArgSpec(
            "status",
            _E,
            enum_values=frozenset(s.value for s in DisputeStatus),
            label="dispute status",
        ),
        _PAGE,
        _PAGE_SIZE,
    ),
    "get_dispute_details": (
        ArgSpec("dispute_id", _U, required=True, label="dispute"),
    ),
}


def validate_tool_call(
    tool_name: str, raw_arguments: dict[str, Any] | None
) -> dict[str, Any]:
    """Validate and coerce LLM-proposed arguments for a read-only tool.

    Returns a clean argument dict ready for the MCP adapter. Raises:
    - ForbiddenError: tool exists but is not read-only.
    - NotFoundError: tool not in the agent catalog.
    - ValidationError: malformed/unsupported arguments.
    - MissingToolArguments: required identifiers absent (→ clarify).
    """
    spec = get_tool_spec(tool_name)  # catalog allowlist — fails closed
    if spec.category != ToolCategory.ACCOUNT_INTELLIGENCE:
        raise ForbiddenError(
            f"Tool '{tool_name}' is not available to Account Intelligence."
        )

    arg_specs = {a.name: a for a in TOOL_ARG_SPECS.get(tool_name, ())}
    raw = raw_arguments or {}
    if not isinstance(raw, dict):
        raise ValidationError("Tool arguments must be a JSON object.")

    unknown = sorted(set(raw) - set(arg_specs))
    if unknown:
        raise ValidationError(
            f"Unsupported arguments for '{tool_name}': {', '.join(unknown)}."
        )

    missing = [
        a.name
        for a in arg_specs.values()
        if a.required and raw.get(a.name) in (None, "")
    ]
    if missing:
        raise MissingToolArguments(tool_name, missing)

    cleaned: dict[str, Any] = {}
    for name, spec_ in arg_specs.items():
        if name not in raw or raw[name] in (None, ""):
            continue
        cleaned[name] = _coerce(name, spec_, raw[name])
    return cleaned


def friendly_missing_labels(tool_name: str, missing: list[str]) -> str:
    """Human-readable list of what the customer must provide."""
    specs = {a.name: a for a in TOOL_ARG_SPECS.get(tool_name, ())}
    labels = [specs.get(m, ArgSpec(m, "")).label or m for m in missing]
    return ", ".join(labels)


def _coerce(name: str, spec: ArgSpec, value: Any) -> Any:
    try:
        if spec.kind == _U:
            return str(uuid.UUID(str(value)))
        if spec.kind == _E:
            text = str(value).strip().upper()
            if text not in spec.enum_values:
                raise ValueError("bad enum")
            return text
        if spec.kind == _I:
            number = int(value)
            if spec.minimum is not None and number < spec.minimum:
                raise ValueError("too small")
            if spec.maximum is not None and number > spec.maximum:
                raise ValueError("too large")
            return number
        if spec.kind == _D:
            return datetime.fromisoformat(str(value).strip()).isoformat()
    except (ValueError, TypeError) as exc:
        raise ValidationError(
            f"Invalid value for '{name}': expected {spec.kind}."
        ) from exc
    return value
