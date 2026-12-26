"""Business service layer for customer Conversations (Phase 7.2).

Framework-agnostic: owns CRUD + ownership enforcement for the
conversation history persisted in PostgreSQL. Does NOT invoke the
LangGraph coordinator — message sending/orchestration is a later step.
"""

from __future__ import annotations

import math
import uuid

from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationError
from app.memory.short_term.models import Conversation, Message
from app.memory.short_term.repository import (
    ConversationRepository,
    MessageRepository,
)
from app.memory.short_term.schemas import (
    ConversationCreateRequest,
    ConversationListResponse,
    ConversationResponse,
    MessageListResponse,
    MessageResponse,
)

_DEFAULT_TITLE = "New conversation"


class ConversationService:
    """Customer conversation management — ownership always enforced."""

    def __init__(
        self,
        db: Session,
        conversation_repository: ConversationRepository,
        message_repository: MessageRepository,
    ) -> None:
        self._db = db
        self._conversations = conversation_repository
        self._messages = message_repository

    def create_conversation(
        self,
        *,
        customer_id: uuid.UUID,
        payload: ConversationCreateRequest,
    ) -> ConversationResponse:
        """Create an empty conversation owned by the customer."""
        title = (payload.title or "").strip() or _DEFAULT_TITLE
        conversation = Conversation(customer_id=customer_id, title=title)
        self._conversations.add(conversation)
        try:
            self._db.flush()
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise
        self._db.refresh(conversation)
        return ConversationResponse.model_validate(conversation)

    def list_conversations(
        self,
        customer_id: uuid.UUID,
        *,
        page: int,
        page_size: int,
    ) -> ConversationListResponse:
        """Return one page of the customer's conversations."""
        items, total = self._conversations.list_for_customer(
            customer_id, page=page, page_size=page_size
        )
        total_pages = math.ceil(total / page_size) if total > 0 else 0
        return ConversationListResponse(
            items=[ConversationResponse.model_validate(c) for c in items],
            total=total,
            page=page,
            page_size=page_size,
            total_pages=total_pages,
        )

    def get_messages(
        self,
        *,
        conversation_id: uuid.UUID,
        customer_id: uuid.UUID,
        limit: int | None = None,
    ) -> MessageListResponse:
        """Return a conversation's history; 404 if not owned."""
        conversation = self._conversations.get_by_id_for_customer(
            conversation_id, customer_id
        )
        if conversation is None:
            raise NotFoundError("Conversation not found.")
        messages = self._messages.list_for_conversation(
            conversation.id, limit=limit
        )
        return MessageListResponse(
            items=[MessageResponse.model_validate(m) for m in messages],
            total=len(messages),
        )

    def delete_conversation(
        self,
        *,
        conversation_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> None:
        """Delete a conversation and its messages (cascade); 404 if foreign."""
        conversation = self._conversations.get_by_id_for_customer(
            conversation_id, customer_id
        )
        if conversation is None:
            raise NotFoundError("Conversation not found.")
        try:
            self._conversations.delete(conversation)
            self._db.commit()
        except Exception:
            self._db.rollback()
            raise


def message_from_turn(
    *,
    conversation_id: uuid.UUID,
    role,
    content: str,
) -> Message:
    """Build (not persist) a Message row for a conversation turn.

    Used by the future chat pipeline to persist USER/ASSISTANT messages.
    Validates content eagerly so blank rows can never reach the DB
    (CHECK constraint ``content_not_blank`` would reject them anyway).
    """
    text = (content or "").strip()
    if not text:
        raise ValidationError("Message content must not be blank.")
    return Message(conversation_id=conversation_id, role=role, content=text)
