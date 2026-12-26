"""Conversations HTTP router (Phase 7.2 — customer conversation history).

Read/manage endpoints only: creating conversations, listing them,
reading message history, and deleting them. Sending a message that
invokes the Coordinator graph is a later phase and intentionally absent.

Ownership is enforced by CurrentCustomerId (JWT → DB) on every endpoint;
foreign conversations resolve to 404 — never 403 — to avoid leaking
existence.
"""

from __future__ import annotations

import uuid

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status

from app.api.dependencies import (
    CurrentAgentAuth,
    CurrentCustomerId,
    DbSession,
)
from app.api.schemas import ErrorResponse
from app.memory.short_term.chat_service import ConversationChatService
from app.memory.short_term.repository import (
    ConversationRepository,
    MessageRepository,
)
from app.memory.short_term.schemas import (
    DEFAULT_PAGE,
    DEFAULT_PAGE_SIZE,
    MAX_PAGE_SIZE,
    ChatMessageCreateRequest,
    ChatTurnResponse,
    ConversationCreateRequest,
    ConversationListResponse,
    ConversationResponse,
    MessageListResponse,
)
from app.memory.short_term.service import ConversationService

router = APIRouter(prefix="/conversations", tags=["Conversations"])

_AUTH_RESPONSES = {
    status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
    status.HTTP_403_FORBIDDEN: {"model": ErrorResponse},
}
_ITEM_RESPONSES = {
    **_AUTH_RESPONSES,
    status.HTTP_404_NOT_FOUND: {"model": ErrorResponse},
}
_CREATE_RESPONSES = {
    **_ITEM_RESPONSES,
    status.HTTP_422_UNPROCESSABLE_CONTENT: {"model": ErrorResponse},
}


def _get_service(db: DbSession) -> ConversationService:
    return ConversationService(
        db,
        ConversationRepository(db),
        MessageRepository(db),
    )


def get_chat_service(db: DbSession) -> ConversationChatService:
    """Build the chat service; overridable in tests to inject a fake graph."""
    return ConversationChatService(
        db,
        ConversationRepository(db),
        MessageRepository(db),
    )


ChatService = Annotated[ConversationChatService, Depends(get_chat_service)]


@router.post(
    "",
    response_model=ConversationResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_CREATE_RESPONSES,
)
def create_conversation(
    payload: ConversationCreateRequest,
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> ConversationResponse:
    """Create a new empty conversation for the authenticated customer."""
    return _get_service(db).create_conversation(
        customer_id=customer_id, payload=payload
    )


@router.get(
    "",
    response_model=ConversationListResponse,
    responses=_AUTH_RESPONSES,
)
def list_conversations(
    db: DbSession,
    customer_id: CurrentCustomerId,
    page: int = Query(default=DEFAULT_PAGE, ge=1),
    page_size: int = Query(default=DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
) -> ConversationListResponse:
    """List the authenticated customer's conversations (paginated)."""
    return _get_service(db).list_conversations(
        customer_id, page=page, page_size=page_size
    )


@router.get(
    "/{conversation_id}/messages",
    response_model=MessageListResponse,
    responses=_ITEM_RESPONSES,
)
def get_conversation_messages(
    conversation_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
    limit: int | None = Query(default=None, ge=1, le=500),
) -> MessageListResponse:
    """Return the chronological message history of an owned conversation."""
    return _get_service(db).get_messages(
        conversation_id=conversation_id,
        customer_id=customer_id,
        limit=limit,
    )


@router.post(
    "/{conversation_id}/messages",
    response_model=ChatTurnResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        **_CREATE_RESPONSES,
        status.HTTP_500_INTERNAL_SERVER_ERROR: {"model": ErrorResponse},
    },
)
async def send_conversation_message(
    conversation_id: uuid.UUID,
    payload: ChatMessageCreateRequest,
    service: ChatService,
    agent_ctx: CurrentAgentAuth,
) -> ChatTurnResponse:
    """Send a customer message through the Coordinator and persist the turn.

    The USER message is committed before graph invocation; the ASSISTANT
    reply is persisted for every known terminal status (COMPLETED,
    AWAITING_CLARIFICATION, FAILED). Unexpected technical failures return
    500 with the USER message preserved — no synthetic reply is invented.
    """
    return await service.send_message(
        conversation_id=conversation_id,
        customer_id=agent_ctx.customer_id,
        content=payload.content,
        agent_ctx=agent_ctx,
    )


@router.delete(
    "/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=_ITEM_RESPONSES,
)
def delete_conversation(
    conversation_id: uuid.UUID,
    db: DbSession,
    customer_id: CurrentCustomerId,
) -> Response:
    """Delete an owned conversation and all its messages."""
    _get_service(db).delete_conversation(
        conversation_id=conversation_id, customer_id=customer_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
