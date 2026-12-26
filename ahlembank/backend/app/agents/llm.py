"""Groq LLM client for agent reasoning (Phase 6.4).

Thin async wrapper over the official ``groq`` SDK. Used by agent nodes for
intent understanding and response synthesis — NEVER for authorization,
identity, or business-rule enforcement.

Security:
- API key comes from settings (``GROQ_API_KEY``), never hardcoded, never
  logged, never placed in exceptions or prompts.
- Missing configuration fails closed with ServiceUnavailableError.
- Provider errors are normalized to LLMError subclasses with safe messages.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.agents.diag import log_stage, mask_text, prompt_digest
from app.core.config import Settings, get_settings
from app.core.exceptions import AppException, ServiceUnavailableError

logger = logging.getLogger(__name__)


class LLMError(AppException):
    """Base error for LLM provider failures. Message is safe to surface."""

    code = "LLM_ERROR"


class LLMUnavailableError(LLMError):
    """Groq is not configured or the provider request failed."""

    code = "LLM_UNAVAILABLE"


class LLMResponseError(LLMError):
    """The provider returned an empty or unparseable response."""

    code = "LLM_RESPONSE_ERROR"


class GroqLLMClient:
    """Async chat-completions client for Groq.

    Usage::

        llm = GroqLLMClient.from_settings()
        text = await llm.complete(system=..., user=...)
        data = await llm.complete_json(system=..., user=...)
    """

    def __init__(self, api_key: str, model: str, *, timeout: float = 30.0) -> None:
        from groq import AsyncGroq  # lazy import keeps module light

        self._model = model
        self._client = AsyncGroq(api_key=api_key, timeout=timeout)

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "GroqLLMClient":
        settings = settings or get_settings()
        if not settings.GROQ_API_KEY or not settings.GROQ_API_KEY.strip():
            raise ServiceUnavailableError(
                "Groq is not configured (GROQ_API_KEY)."
            )
        return cls(
            settings.GROQ_API_KEY.strip(),
            settings.GROQ_MODEL,
            timeout=settings.GROQ_TIMEOUT_SECONDS,
        )

    async def complete(
        self,
        *,
        system: str,
        user: str,
        json_mode: bool = False,
        max_tokens: int = 1024,
    ) -> str:
        """Single-turn completion; returns raw assistant text."""
        try:
            kwargs: dict[str, Any] = {}
            if json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            response = await self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                max_tokens=max_tokens,
                temperature=0.2,
                **kwargs,
            )
        except Exception as exc:  # groq.APIError & transport errors
            # Never include provider payloads — they may echo request data.
            logger.warning("Groq completion failed: %s", type(exc).__name__)
            raise LLMUnavailableError(
                "The language model provider is unavailable."
            ) from exc

        try:
            text = response.choices[0].message.content or ""
        except (AttributeError, IndexError, TypeError) as exc:
            raise LLMResponseError("Empty response from language model.") from exc
        if not text.strip():
            raise LLMResponseError("Empty response from language model.")
        choice = response.choices[0] if response.choices else None
        finish_reason = getattr(choice, "finish_reason", None)
        log_stage(
            "LLM_CALL",
            model=self._model,
            json_mode=json_mode,
            max_tokens=max_tokens,
            system_sha=prompt_digest(system)["sha"],
            system_len=len(system),
            finish_reason=finish_reason,
            truncated=(finish_reason == "length"),
            content_len=len(text),
            content_sha=prompt_digest(text)["sha"],
            content_preview=mask_text(text[:400]),
        )
        return text

    async def complete_json(
        self, *, system: str, user: str, max_tokens: int = 1024
    ) -> dict[str, Any]:
        """JSON-mode completion parsed to a dict; LLMResponseError on bad JSON."""
        text = await self.complete(
            system=system, user=user, json_mode=True, max_tokens=max_tokens
        )
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMResponseError(
                "Language model returned invalid JSON."
            ) from exc
        if not isinstance(data, dict):
            raise LLMResponseError(
                "Language model returned a non-object JSON payload."
            )
        return data


__all__ = [
    "GroqLLMClient",
    "LLMError",
    "LLMResponseError",
    "LLMUnavailableError",
]
