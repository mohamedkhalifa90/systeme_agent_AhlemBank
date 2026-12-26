"""SQLAlchemy 2.0 repositories for Conversation/Message (Phase 7.2).

Pure data access: no business rules, no FastAPI/HTTP dependencies.
Ownership scoping is always enforced directly in SQL WHERE clauses —
a conversation belonging to another customer resolves to None (404).
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.memory.short_term.models import Conversation, Message


class ConversationRepository:
    """Data access methods for Conversation records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_for_customer(
        self,
        customer_id: uuid.UUID,
        *,
        page: int,
        page_size: int,
    ) -> tuple[list[Conversation], int]:
        """Return one page of a customer's conversations + total count."""
        base = select(Conversation).where(
            Conversation.customer_id == customer_id
        )
        total = int(
            self._db.scalar(
                select(func.count()).select_from(base.subquery())
            )
            or 0
        )
        stmt = (
            base.order_by(Conversation.created_at.desc(), Conversation.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        return list(self._db.scalars(stmt).all()), total

    def get_by_id_for_customer(
        self,
        conversation_id: uuid.UUID,
        customer_id: uuid.UUID,
    ) -> Conversation | None:
        """Return a conversation only if it belongs to the customer."""
        stmt = select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.customer_id == customer_id,
        )
        return self._db.scalar(stmt)

    def add(self, conversation: Conversation) -> Conversation:
        self._db.add(conversation)
        return conversation

    def delete(self, conversation: Conversation) -> None:
        """Delete a conversation; messages cascade via ORM relationship."""
        self._db.delete(conversation)


class MessageRepository:
    """Data access methods for Message records."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def list_for_conversation(
        self,
        conversation_id: uuid.UUID,
        *,
        limit: int | None = None,
    ) -> list[Message]:
        """Return messages of a conversation in chronological order."""
        stmt = (
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        return list(self._db.scalars(stmt).all())

    def add(self, message: Message) -> Message:
        self._db.add(message)
        return message
