"""Phase 7.5 unit tests — shared LangGraph checkpointer lifecycle.

Covers start/stop of the process-wide checkpointer used by the FastAPI
lifespan, the pass-through factory used by ConversationChatService, and
multi-conversation reuse of a single MemorySaver. No live DB, no LLM,
no credentials.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import TypedDict

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from langgraph.checkpoint.memory import MemorySaver  # noqa: E402
from langgraph.graph import END, START, StateGraph  # noqa: E402

from app.agents import checkpoints  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.memory.short_term import chat_service  # noqa: E402


def _memory_settings() -> Settings:
    return Settings(AGENT_CHECKPOINT_BACKEND="memory")


def test_start_memory_checkpointer_is_shared_and_idempotent() -> None:
    async def main() -> None:
        try:
            saver = await checkpoints.start_agent_checkpointer(
                _memory_settings()
            )
            assert isinstance(saver, MemorySaver)
            assert checkpoints.get_shared_agent_checkpointer() is saver
            # Second call returns the same instance — setup once.
            again = await checkpoints.start_agent_checkpointer(
                _memory_settings()
            )
            assert again is saver
        finally:
            await checkpoints.stop_agent_checkpointer()
        assert checkpoints.get_shared_agent_checkpointer() is None

    asyncio.run(main())


def test_default_factory_yields_shared_saver_without_closing() -> None:
    async def main() -> None:
        try:
            saver = await checkpoints.start_agent_checkpointer(
                _memory_settings()
            )
            factory = chat_service._default_checkpointer_factory()
            async with factory as cp:
                assert cp is saver
            # Still usable after the "request" scope exits — shared.
            assert checkpoints.get_shared_agent_checkpointer() is saver
        finally:
            await checkpoints.stop_agent_checkpointer()

    asyncio.run(main())


def test_default_factory_falls_back_when_no_shared_saver(
    monkeypatch,
) -> None:
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_open(settings=None):
        yield "one-shot-saver"

    # No shared saver + patched one-shot factory → deterministic, no DB.
    monkeypatch.setattr(
        checkpoints, "open_agent_checkpointer", fake_open
    )

    async def main() -> None:
        assert checkpoints.get_shared_agent_checkpointer() is None
        cm = chat_service._default_checkpointer_factory()
        async with cm as cp:
            assert cp == "one-shot-saver"

    asyncio.run(main())


class _TinyState(TypedDict, total=False):
    x: int


def test_shared_saver_serves_multiple_conversations() -> None:
    """One shared saver stores independent checkpoints per thread_id."""

    async def main() -> None:
        try:
            saver = await checkpoints.start_agent_checkpointer(
                _memory_settings()
            )
            graph = StateGraph(_TinyState)
            graph.add_node("n", lambda s: {"x": 1})
            graph.add_edge(START, "n")
            graph.add_edge("n", END)
            compiled = graph.compile(checkpointer=saver)

            for thread_id in ("conv-a", "conv-b"):
                config = {"configurable": {"thread_id": thread_id}}
                await compiled.ainvoke({"x": 0}, config)
                snapshot = await compiled.aget_state(config)
                assert snapshot.values.get("x") == 1
        finally:
            await checkpoints.stop_agent_checkpointer()

    asyncio.run(main())
