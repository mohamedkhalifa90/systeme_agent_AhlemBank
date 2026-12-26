"""Pydantic schemas for the Conversations API (Phase 7.2)."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import Field

from app.api.schemas import ApiSchema
from app.memory.short_term.models import MessageRole

DEFAULT_PAGE = 1
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


class ConversationCreateRequest(ApiSchema):
    """Optional title for a new conversation (auto-titled if omitted)."""

    title: str | None = Field(default=None, max_length=200)


class ConversationResponse(ApiSchema):
    """Public representation of a customer's conversation."""

    id: uuid.UUID
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationListResponse(ApiSchema):
    """Paginated wrapper for a customer's conversations."""

    items: list[ConversationResponse]
    total: int
    page: int
    page_size: int
    total_pages: int


class MessageResponse(ApiSchema):
    """Public representation of one conversation message."""

    id: uuid.UUID
    role: MessageRole
    content: str
    created_at: datetime


class MessageListResponse(ApiSchema):
    """Ordered wrapper for a conversation's message history."""

    items: list[MessageResponse]
    total: int


class ChatMessageCreateRequest(ApiSchema):
    """Customer message submitted to the Coordinator (Phase 7.3)."""

    content: str = Field(min_length=1, max_length=4000)


class ChatTurnResponse(ApiSchema):
    """Result of one chat turn: persisted USER + ASSISTANT messages."""

    conversation_id: uuid.UUID
    user_message: MessageResponse
    assistant_message: MessageResponse
    workflow_status: str
    detected_intent: str | None = None
    clarification_question: str | None = None
