"""Temporary diagnostic instrumentation for multi-turn debugging.

TEMPORARY — remove once the Phase 7.4 E2E investigation is closed.

Provides a per-invocation correlation id (the LangGraph ``thread_id``,
which equals ``str(conversation.id)``) propagated through a ContextVar,
plus stage-tagged structured log helpers and value/prompt masking so
account numbers, beneficiary names and other customer data are never
logged in clear text.

NEVER log: JWTs, access/refresh tokens, passwords, API keys, auth
objects, customer_id/user_id/role.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from contextvars import ContextVar, Token
from typing import Any

logger = logging.getLogger("diag.agents")

_diag_var: ContextVar[str | None] = ContextVar("diag_correlation", default=None)

_DIGIT_RUN = re.compile(r"\d{4,}")
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
# Capitalized multi-word names (e.g. "Sami Ben Ali") → masked.
_NAME_RE = re.compile(r"\b([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+)+)\b")


def bind_diag_context(correlation_id: str) -> Token:
    return _diag_var.set(correlation_id)


def reset_diag_context(token: Token) -> None:
    _diag_var.reset(token)


def diag_id() -> str:
    return _diag_var.get() or "-"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:10]


def mask_value(value: Any) -> Any:
    """Mask a single value for logs — keeps shape, hides content."""
    if isinstance(value, str):
        if not value:
            return value
        return f"«{value[:2]}…{value[-2:]}#{_sha(value)}»"
    if isinstance(value, dict):
        return {k: mask_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_value(v) for v in value]
    return value


def mask_text(text: str) -> str:
    """Mask a free-text prompt for logs.

    - UUIDs → «uuid»
    - runs of ≥4 digits (account/phone-like) → «num#hash»
    - Capitalized multi-word names → «name#hash»
    Everything else (labels, instructions) stays readable.
    """
    out = _UUID_RE.sub("«uuid»", text)
    out = _DIGIT_RUN.sub(lambda m: f"«num:{len(m.group(0))}#{_sha(m.group(0))}»", out)
    out = _NAME_RE.sub(lambda m: f"«name#{_sha(m.group(0))}»", out)
    return out


def prompt_digest(text: str) -> dict[str, Any]:
    """Length + stable hash + masked preview of a prompt."""
    return {
        "len": len(text),
        "sha": _sha(text),
        "preview": mask_text(text[:400]),
    }


def prompt_contains(text: str, needle: str) -> bool:
    return needle in text


def log_stage(stage: str, **fields: Any) -> None:
    """Emit one structured diagnostic record for the current turn."""
    try:
        payload = json.dumps(fields, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        payload = repr(fields)
    logger.info("DIAG stage=%s conv=%s %s", stage, diag_id(), payload)
