"""Deterministic argument validation for Banking Operations tools (6.5).

Mirrors the real MCP write-tool signatures (verified against
mcp-server/banking_mcp/tools/*.py and backend pydantic schemas):

- create_beneficiary(name, bank_name, account_number, is_internal?,
  internal_account_id?)
- delete_beneficiary(beneficiary_id)
- prepare_transfer(source_account_id, beneficiary_id, amount, currency?,
  description?, idempotency_key?)
- cancel_transfer(transfer_id)
- request_card_action(card_id, request_type, reason)
- create_dispute(transaction_id, reason, description)

The LLM proposes; this module disposes. Only BANKING_OPERATIONS catalog
tools are valid — read tools and everything else are rejected before the
adapter runs. Missing required fields raise MissingToolArguments so the
agent asks the customer instead of guessing.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from app.agents.mcp_tools import ToolCategory, get_tool_spec
from app.banking.cards.models import CardRequestType
from app.core.exceptions import ForbiddenError, ValidationError


class MissingToolArguments(Exception):
    """Required operation arguments absent — agent should clarify."""

    def __init__(self, tool_name: str, missing: list[str]) -> None:
        super().__init__(f"Missing arguments for {tool_name}: {missing}")
        self.tool_name = tool_name
        self.missing = missing


@dataclass(frozen=True)
class ArgSpec:
    name: str
    kind: str  # uuid|enum|decimal|currency|text|bool
    required: bool = False
    enum_values: frozenset[str] = field(default_factory=frozenset)
    min_length: int | None = None
    max_length: int | None = None
    label: str = ""


_U = "uuid"
_E = "enum"
_D = "decimal"
_C = "currency"
_T = "text"
_B = "bool"

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

TOOL_ARG_SPECS: dict[str, tuple[ArgSpec, ...]] = {
    "create_beneficiary": (
        ArgSpec("name", _T, required=True, min_length=1, max_length=150,
                label="beneficiary name"),
        ArgSpec("bank_name", _T, required=True, min_length=1, max_length=150,
                label="bank name"),
        ArgSpec("account_number", _T, required=True, min_length=1,
                max_length=34, label="account number"),
        ArgSpec("is_internal", _B, label="internal account flag"),
        ArgSpec("internal_account_id", _U, label="internal account"),
    ),
    "delete_beneficiary": (
        ArgSpec("beneficiary_id", _U, required=True,
                label="beneficiary name, account number or id"),
    ),
    "prepare_transfer": (
        ArgSpec("source_account_id", _U, required=True,
                label="source account number or id"),
        ArgSpec("beneficiary_id", _U, required=True,
                label="beneficiary name, account number or id"),
        ArgSpec("amount", _D, required=True, label="amount"),
        ArgSpec("currency", _C, label="currency"),
        ArgSpec("description", _T, max_length=500, label="description"),
        ArgSpec("idempotency_key", _T, min_length=8, max_length=128,
                label="reference"),
    ),
    "cancel_transfer": (
        ArgSpec("transfer_id", _U, required=True, label="transfer"),
    ),
    "request_card_action": (
        ArgSpec("card_id", _U, required=True,
                label="card (last 4 digits or masked number)"),
        ArgSpec("request_type", _E, required=True,
                enum_values=frozenset(t.value for t in CardRequestType),
                label="block or unblock"),
        ArgSpec("reason", _T, required=True, min_length=1, max_length=1000,
                label="reason"),
    ),
    "create_dispute": (
        ArgSpec("transaction_id", _U, required=True, label="transaction"),
        ArgSpec("reason", _T, required=True, min_length=1, max_length=200,
                label="dispute reason"),
        ArgSpec("description", _T, required=True, min_length=1,
                max_length=2000, label="dispute description"),
    ),
}


def validate_tool_call(
    tool_name: str, raw_arguments: dict[str, Any] | None
) -> dict[str, Any]:
    """Validate and coerce LLM-proposed arguments for an operations tool.

    Raises ForbiddenError (read-only/unknown-category tool), NotFoundError
    (not in catalog), ValidationError (malformed args), or
    MissingToolArguments (required fields absent → clarify).
    """
    spec = get_tool_spec(tool_name)  # catalog allowlist — fails closed
    if spec.category != ToolCategory.BANKING_OPERATIONS:
        raise ForbiddenError(
            f"Tool '{tool_name}' is not available to Banking Operations."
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
        if spec.kind == _D:
            amount = Decimal(str(value).strip())
            if amount <= 0:
                raise ValueError("non-positive")
            # Backend contract: max_digits=18, decimal_places=2
            if amount.as_tuple().exponent < -2:
                raise ValueError("too many decimals")
            if len(amount.as_tuple().digits) > 18:
                raise ValueError("too many digits")
            return str(amount)
        if spec.kind == _C:
            text = str(value).strip().upper()
            if not _CURRENCY_RE.match(text):
                raise ValueError("bad currency")
            return text
        if spec.kind == _T:
            text = str(value).strip()
            if spec.min_length is not None and len(text) < spec.min_length:
                raise ValueError("too short")
            if spec.max_length is not None and len(text) > spec.max_length:
                raise ValueError("too long")
            if not text:
                raise ValueError("blank")
            return text
        if spec.kind == _B:
            if isinstance(value, bool):
                return value
            if str(value).strip().lower() in ("true", "false"):
                return str(value).strip().lower() == "true"
            raise ValueError("bad bool")
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise ValidationError(
            f"Invalid value for '{name}': {exc}"
        ) from exc
    return value
