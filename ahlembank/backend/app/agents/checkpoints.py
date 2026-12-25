"""LangGraph checkpointer factory (Phase 6.2).

Checkpointing persists ORCHESTRATION state only (conversation, workflow
status, references) — never business truth (PostgreSQL) and never credentials
(AgentAuthContext is runtime-only by construction).

Backends:
- ``memory``  : in-memory MemorySaver — development/tests only; state is lost
  on restart and is NOT shared across processes.
- ``postgres``: AsyncPostgresSaver — durable checkpoints in PostgreSQL,
  isolated in LangGraph's own ``checkpoints``/``checkpoint_blobs``/
  ``checkpoint_writes``/``checkpoint_migrations`` tables (created by
  ``saver.setup()``). These tables are LangGraph infrastructure, NOT banking
  business tables — no Alembic migration manages them.

Thread isolation is provided by ``configurable.thread_id`` per conversation.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver

from app.core.config import Settings, get_settings
from app.core.exceptions import ServiceUnavailableError


def get_checkpointer(backend: str | None = None) -> BaseCheckpointSaver:
    """Return a synchronous checkpointer for the given backend.

    Only ``memory`` is supported synchronously; use
    :func:`open_agent_checkpointer` for the PostgreSQL backend.
    """
    backend = (backend or get_settings().AGENT_CHECKPOINT_BACKEND).lower()
    if backend == "memory":
        return MemorySaver()
    raise ServiceUnavailableError(
        "PostgreSQL checkpointing requires the async factory "
        "open_agent_checkpointer() (AGENT_CHECKPOINT_BACKEND=postgres)."
    )


@asynccontextmanager
async def open_agent_checkpointer(
    settings: Settings | None = None,
) -> AsyncIterator[BaseCheckpointSaver]:
    """Open the configured checkpointer; caller must use as async context.

    Example::

        async with open_agent_checkpointer() as checkpointer:
            graph = build_graph(checkpointer=checkpointer)
            await graph.ainvoke(state, config)
    """
    settings = settings or get_settings()
    backend = settings.AGENT_CHECKPOINT_BACKEND.lower()

    if backend == "memory":
        yield MemorySaver()
        return

    if backend == "postgres":
        if not settings.DATABASE_URL:
            raise ServiceUnavailableError(
                "AGENT_CHECKPOINT_BACKEND=postgres requires DATABASE_URL."
            )
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(
            settings.DATABASE_URL
        ) as saver:
            await saver.setup()
            yield saver
        return

    raise ServiceUnavailableError(
        f"Unknown AGENT_CHECKPOINT_BACKEND '{backend}'."
    )
