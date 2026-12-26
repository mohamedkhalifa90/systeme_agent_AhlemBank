"""Conversation chat service — persists turns and invokes the Coordinator (7.3).

Flow per POST /conversations/{id}/messages:

1. Ownership check (404 for foreign conversations).
2. USER message committed BEFORE any graph work — never lost.
3. ``thread_id = str(conversation.id)`` — stable across turns.
4. Checkpoint snapshot read (``aget_state``) to compose the request with
   pending-clarification context when the previous turn ended in
   AWAITING_CLARIFICATION. DB history is NEVER re-injected — the
   checkpoint already holds prior orchestration state, and only the new
   HumanMessage is appended via ``add_messages`` (no duplication).
5. ``graph.ainvoke`` under a per-conversation asyncio.Lock with the
   request-scoped AgentAuthContext bound via ContextVar (reset in
   ``finally`` — also on exception).
6. ASSISTANT message persisted from ``final_response`` for every known
   terminal status (COMPLETED / AWAITING_CLARIFICATION / FAILED — all
   carry a customer-facing response by construction).

Error policy (Phase 7.3 decision):
- Known graph results → HTTP 201 with the persisted turn.
- Unexpected technical exceptions → propagate (HTTP 500); the USER
  message stays committed, NO synthetic ASSISTANT reply is invented, the
  ContextVar is always reset, and the error is logged without tokens.

Concurrency: the per-conversation lock is IN-PROCESS ONLY — it serializes
turns within one worker. It does NOT coordinate across multiple workers or
processes; a distributed lock would be required for that (deferred — no
demonstrated need yet).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from contextlib import (
    AbstractAsyncContextManager,
    asynccontextmanager,
)
from typing import Any

from langchain_core.messages import HumanMessage
from sqlalchemy.orm import Session

from app.agents.auth import (
    AgentAuthContext,
    reset_agent_auth_context,
    set_agent_auth_context,
)
from app.agents.diag import (
    bind_diag_context,
    log_stage,
    mask_text,
    mask_value,
    reset_diag_context,
)
from app.agents.state import WorkflowStatus
from app.core.exceptions import NotFoundError
from app.memory.short_term.models import MessageRole
from app.memory.short_term.repository import (
    ConversationRepository,
    MessageRepository,
)
from app.memory.short_term.schemas import (
    ChatTurnResponse,
    MessageResponse,
)
from app.memory.short_term.service import message_from_turn

logger = logging.getLogger(__name__)

_ASSISTANT_FALLBACK = (
    "I'm sorry, something went wrong while processing your request. "
    "Please try again."
)

# In-process per-conversation locks. Bounded by the number of distinct
# conversations ever chatted with in this worker — acceptable for now;
# revisit with a distributed lock if multi-worker deployment lands.
_CONVERSATION_LOCKS: dict[uuid.UUID, asyncio.Lock] = {}


def _conversation_lock(conversation_id: uuid.UUID) -> asyncio.Lock:
    lock = _CONVERSATION_LOCKS.get(conversation_id)
    if lock is None:
        lock = asyncio.Lock()
        _CONVERSATION_LOCKS[conversation_id] = lock
    return lock


@asynccontextmanager
async def _pass_through_checkpointer(saver: Any):
    """Yield an already-open shared checkpointer without closing it."""
    yield saver


def _default_checkpointer_factory():
    """Checkpointer source for one invocation.

    Under the FastAPI lifespan a single process-wide saver is reused
    (setup() ran once at startup). Outside it — tests, scripts — fall
    back to a one-shot saver per invocation.
    """
    from app.agents import checkpoints

    shared = checkpoints.get_shared_agent_checkpointer()
    if shared is not None:
        return _pass_through_checkpointer(shared)
    return checkpoints.open_agent_checkpointer()


def _default_graph_factory(checkpointer: Any) -> Any:
    """Build the production Coordinator graph for one invocation."""
    from app.agents.coordinator.nodes import build_coordinator_graph
    from app.agents.llm import GroqLLMClient

    return build_coordinator_graph(
        llm=GroqLLMClient.from_settings(), checkpointer=checkpointer
    )


CheckpointerFactory = Callable[[], AbstractAsyncContextManager[Any]]
GraphFactory = Callable[[Any], Any]


def _status_value(status: Any) -> str | None:
    value = getattr(status, "value", status)
    return str(value) if value is not None else None


async def _compose_user_request(graph: Any, config: dict, content: str) -> str:
    """Compose the request sent to classification.

    When the checkpoint's last turn ended in AWAITING_CLARIFICATION, the
    pending assistant question is prepended so a short reply ("yes",
    "the first one") remains interpretable — without touching the agents
    and without re-injecting DB history.
    """
    try:
        snapshot = await graph.aget_state(config)
    except Exception:
        logger.warning(
            "Could not read checkpoint state; proceeding without "
            "clarification context.",
            exc_info=True,
        )
        return content
    values = getattr(snapshot, "values", None) or {}
    prev_status = _status_value(values.get("workflow_status"))
    prev_pending_op = values.get("pending_operation")
    prev_question = values.get("pending_clarification_question")

    # Preferred path: structured pending_operation checkpointed by the
    # Coordinator/specialist — preserves original request, pending
    # question and arguments collected so far.
    pending = values.get("pending_operation")
    if isinstance(pending, dict) and pending.get("original_request"):
        lines = [f"Original request: {pending['original_request']}"]
        question = pending.get("question") or values.get(
            "pending_clarification_question"
        )
        if isinstance(question, str) and question.strip():
            lines.append(f"Assistant asked: {question.strip()}")
        collected = pending.get("collected_args")
        if isinstance(collected, dict) and collected:
            provided = ", ".join(
                f"{key}={value}" for key, value in collected.items()
            )
            lines.append(f"Already provided: {provided}")
        lines.append(f"Customer reply: {content}")
        request = "\n".join(lines)
        log_stage(
            "CHAT_CONTEXT",
            prev_status=prev_status,
            prev_pending_operation=mask_value(prev_pending_op),
            prev_question=mask_value(prev_question),
            composed_request=mask_text(request),
        )
        return request

    # Legacy fallback: question-only context (checkpoints written before
    # pending_operation existed, or coordinator-level clarifies).
    status = _status_value(values.get("workflow_status"))
    pending_q = values.get("pending_clarification_question")
    if (
        status == WorkflowStatus.AWAITING_CLARIFICATION.value
        and isinstance(pending_q, str)
        and pending_q.strip()
    ):
        request = (
            f"Assistant asked: {pending_q.strip()}\n"
            f"Customer reply: {content}"
        )
        log_stage(
            "CHAT_CONTEXT",
            prev_status=prev_status,
            prev_pending_operation=mask_value(prev_pending_op),
            prev_question=mask_value(prev_question),
            composed_request=mask_text(request),
            mode="legacy_question_only",
        )
        return request
    log_stage(
        "CHAT_CONTEXT",
        prev_status=prev_status,
        prev_pending_operation=mask_value(prev_pending_op),
        prev_question=mask_value(prev_question),
        composed_request=mask_text(content),
        mode="plain",
    )
    return content


class ConversationChatService:
    """Persist conversation turns and run them through the Coordinator."""

    def __init__(
        self,
        db: Session,
        conversation_repository: ConversationRepository,
        message_repository: MessageRepository,
        *,
        graph_factory: GraphFactory | None = None,
        checkpointer_factory: CheckpointerFactory | None = None,
    ) -> None:
        self._db = db
        self._conversations = conversation_repository
        self._messages = message_repository
        self._graph_factory = graph_factory or _default_graph_factory
        self._checkpointer_factory = (
            checkpointer_factory or _default_checkpointer_factory
        )

    async def send_message(
        self,
        *,
        conversation_id: uuid.UUID,
        customer_id: uuid.UUID,
        content: str,
        agent_ctx: AgentAuthContext,
    ) -> ChatTurnResponse:
        """Persist USER, invoke the Coordinator, persist ASSISTANT."""
        # Ownership first — foreign conversations resolve to 404.
        conversation = self._conversations.get_by_id_for_customer(
            conversation_id, customer_id
        )
        if conversation is None:
            raise NotFoundError("Conversation not found.")

        text = (content or "").strip()
        user_message = message_from_turn(
            conversation_id=conversation.id,
            role=MessageRole.USER,
            content=text,
        )
        self._messages.add(user_message)
        self._commit_or_raise()
        self._db.refresh(user_message)
        # refresh() opened a new read transaction on this session. Close it
        # BEFORE any long-running work (LangGraph, Groq, MCP, checkpointer
        # setup): an idle-in-transaction session holds snapshot locks that
        # can block PostgreSQL DDL such as CREATE INDEX CONCURRENTLY run by
        # saver.setup(). expire_on_commit=False keeps user_message loaded.
        self._db.commit()

        thread_id = str(conversation.id)
        config = {"configurable": {"thread_id": thread_id}}

        diag_token = bind_diag_context(thread_id)
        try:
            async with _conversation_lock(conversation.id):
                async with self._checkpointer_factory() as checkpointer:
                    graph = self._graph_factory(checkpointer)
                    user_request = await _compose_user_request(
                        graph, config, text
                    )
                    ctx_token = set_agent_auth_context(agent_ctx)
                    try:
                        result = await graph.ainvoke(
                            {
                                "user_request": user_request,
                                "messages": [HumanMessage(content=text)],
                            },
                            config,
                        )
                    except Exception:
                        # No synthetic ASSISTANT reply — USER stays committed,
                        # ContextVar is reset below, error propagates as 500.
                        logger.exception(
                            "Coordinator invocation failed for conversation %s.",
                            conversation.id,
                        )
                        raise
                    finally:
                        reset_agent_auth_context(ctx_token)
        finally:
            reset_diag_context(diag_token)

        log_stage(
            "PENDING_OPERATION_UPDATE",
            workflow_status=_status_value(result.get("workflow_status")),
            detected_intent=_status_value(result.get("detected_intent")),
            selected_agent=result.get("selected_agent"),
            pending_operation=mask_value(result.get("pending_operation")),
            pending_question=mask_value(
                result.get("pending_clarification_question")
            ),
        )

        status = _status_value(result.get("workflow_status")) or "UNKNOWN"
        final_text = (
            (result.get("final_response") or "").strip()
            or _ASSISTANT_FALLBACK
        )
        detected = result.get("detected_intent")
        pending = result.get("pending_clarification_question")
        assistant_message = message_from_turn(
            conversation_id=conversation.id,
            role=MessageRole.ASSISTANT,
            content=final_text,
        )
        self._messages.add(assistant_message)
        self._commit_or_raise()
        self._db.refresh(assistant_message)

        return ChatTurnResponse(
            conversation_id=conversation.id,
            user_message=MessageResponse.model_validate(user_message),
            assistant_message=MessageResponse.model_validate(
                assistant_message
            ),
            workflow_status=status,
            detected_intent=(
                _status_value(detected)
                if detected is not None
                else None
            ),
            clarification_question=(
                pending
                if status == WorkflowStatus.AWAITING_CLARIFICATION.value
                and isinstance(pending, str)
                else None
            ),
        )

    def _commit_or_raise(self) -> None:
        try:
            self._db.flush()
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise
