"""Phase 6.6 live integration test — real Groq API via GroqLLMClient.

Runs only when GROQ_API_KEY is configured (root .env or environment).
Exercises the REAL Groq API: plain completion + JSON-mode completion.

Safety:
- Skipped entirely without GROQ_API_KEY — never uses fake credentials.
- The API key is never printed, logged, or asserted on.
- Single attempt per call — no retry loops burning credits.
- Provider errors surface as LLMError subclasses (safe messages).
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agents.llm import GroqLLMClient
from app.core.config import get_settings

pytestmark = pytest.mark.skipif(
    not (get_settings().GROQ_API_KEY or "").strip(),
    reason="GROQ_API_KEY not configured; skipping live Groq test.",
)


def test_groq_configuration_loads():
    """Settings expose a key and a non-deprecated model — values only."""
    settings = get_settings()
    assert settings.GROQ_API_KEY.strip()  # presence only, never the value
    assert settings.GROQ_MODEL  # model name is safe to assert on
    assert "llama-3.3-70b" not in settings.GROQ_MODEL  # deprecated model


def test_groq_plain_completion():
    """Real chat completion returns a non-empty response."""
    llm = GroqLLMClient.from_settings()

    async def main():
        return await llm.complete(
            system="You are a connectivity check.",
            user='Reply with exactly: AhlemBank Groq connection successful.',
            # gpt-oss-* are reasoning models — headroom for reasoning tokens
            max_tokens=512,
        )

    text = asyncio.run(main())
    assert text.strip()
    print(f"Groq completion returned: {text}")
    assert "AhlemBank" in text


def test_groq_json_mode():
    """JSON-mode completion returns a parseable dict via complete_json."""
    llm = GroqLLMClient.from_settings()

    async def main():
        return await llm.complete_json(
            system=(
                "Classify the banking request. Respond with JSON only: "
                '{"intent": "<INTENT>", "confidence": <0-1>}.'
            ),
            user="What is my account balance?",
            # reasoning models need headroom or JSON validation gets ""
            max_tokens=512,
        )

    data = asyncio.run(main())
    assert isinstance(data, dict)
    assert "intent" in data
    print(f"Groq JSON-mode completion returned: {data}")
    assert isinstance(data["confidence"], (int, float))
