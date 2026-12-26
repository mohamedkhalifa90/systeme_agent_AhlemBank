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
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver

from app.core.config import Settings, get_settings
from app.core.exceptions import ServiceUnavailableError


def _psycopg_conn_string(url: str) -> str:
    """Rewrite a SQLAlchemy-style URL into a psycopg-compatible one.

    ``settings.DATABASE_URL`` is SQLAlchemy-flavored
    (``postgresql+psycopg://…``) because the ORM needs the driver suffix.
    ``AsyncPostgresSaver.from_conn_string`` hands the string to psycopg
    directly, which rejects ``+driver`` schemes. Only the scheme is
    rewritten — credentials, host, port, database and percent-encoding
    are preserved byte-for-byte. Non-PostgreSQL URLs pass through.
    """
    scheme, sep, rest = url.partition("://")
    if sep and "+" in scheme:
        base = scheme.split("+", 1)[0]
        if base in ("postgresql", "postgres"):
            return f"{base}://{rest}"
    return url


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
            _psycopg_conn_string(settings.DATABASE_URL)
        ) as saver:
            await saver.setup()
            yield saver
        return

    raise ServiceUnavailableError(
        f"Unknown AGENT_CHECKPOINT_BACKEND '{backend}'."
    )


# --- Shared process-wide checkpointer (FastAPI lifespan) ---
#
# The per-request open_agent_checkpointer() above remains for one-shot
# contexts (tests, scripts). The FastAPI app instead starts ONE saver at
# startup — saver.setup() (DDL/migrations) runs exactly once, and every
# request reuses the same pool instead of opening/closing connections per
# message. This also removes the per-request CREATE INDEX CONCURRENTLY
# that could deadlock against open business transactions.

_shared_saver: BaseCheckpointSaver | None = None
_shared_stack: AsyncExitStack | None = None


async def start_agent_checkpointer(
    settings: Settings | None = None,
) -> BaseCheckpointSaver:
    """Create the process-wide checkpointer; call once at app startup.

    ``memory`` → shared MemorySaver (multi-turn works within the process).
    ``postgres`` → AsyncPostgresSaver pool opened once, ``setup()`` run
    once, both held until :func:`stop_agent_checkpointer`.
    """
    global _shared_saver, _shared_stack
    if _shared_saver is not None:
        return _shared_saver

    settings = settings or get_settings()
    backend = settings.AGENT_CHECKPOINT_BACKEND.lower()

    if backend == "memory":
        _shared_saver = MemorySaver()
        return _shared_saver

    if backend == "postgres":
        if not settings.DATABASE_URL:
            raise ServiceUnavailableError(
                "AGENT_CHECKPOINT_BACKEND=postgres requires DATABASE_URL."
            )
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        stack = AsyncExitStack()
        try:
            saver = await stack.enter_async_context(
                AsyncPostgresSaver.from_conn_string(
                    _psycopg_conn_string(settings.DATABASE_URL)
                )
            )
            await saver.setup()
        except Exception:
            await stack.aclose()
            raise
        _shared_stack = stack
        _shared_saver = saver
        return saver

    raise ServiceUnavailableError(
        f"Unknown AGENT_CHECKPOINT_BACKEND '{backend}'."
    )


async def stop_agent_checkpointer() -> None:
    """Close the shared checkpointer pool; call once at app shutdown."""
    global _shared_saver, _shared_stack
    stack, _shared_stack = _shared_stack, None
    _shared_saver = None
    if stack is not None:
        await stack.aclose()


def get_shared_agent_checkpointer() -> BaseCheckpointSaver | None:
    """Return the lifespan-managed saver, or None outside the app context."""
    return _shared_saver
