"""Mapping between persisted Message rows and LangChain BaseMessage (7.2).

Direction DB → LangChain is used to inject bounded history into
graph state; LangChain → DB persists USER/ASSISTANT turns. SYSTEM rows
are supported for future use but never produced by the chat pipeline.

IMPORTANT (Phase 7.2 boundary): this module only converts VALUES. It does
not decide how much history enters a checkpointed thread — callers must
avoid re-injecting history into a thread that already holds a checkpoint
(add_messages reducer would duplicate entries).
"""

from __future__ import annotations

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from app.memory.short_term.models import Message, MessageRole

_ROLE_TO_MESSAGE: dict[MessageRole, type[BaseMessage]] = {
    MessageRole.USER: HumanMessage,
    MessageRole.ASSISTANT: AIMessage,
    MessageRole.SYSTEM: SystemMessage,
}

_MESSAGE_TO_ROLE: dict[type[BaseMessage], MessageRole] = {
    HumanMessage: MessageRole.USER,
    AIMessage: MessageRole.ASSISTANT,
    SystemMessage: MessageRole.SYSTEM,
}


def to_base_message(message: Message) -> BaseMessage:
    """Convert one persisted Message row to a LangChain message."""
    cls = _ROLE_TO_MESSAGE.get(message.role, HumanMessage)
    return cls(content=message.content)


def to_base_messages(messages: list[Message]) -> list[BaseMessage]:
    """Convert an ordered list of Message rows to LangChain messages."""
    return [to_base_message(m) for m in messages]


def role_for_base_message(message: BaseMessage) -> MessageRole:
    """Map a LangChain message back to its persisted MessageRole."""
    for cls, role in _MESSAGE_TO_ROLE.items():
        if isinstance(message, cls):
            return role
    # ToolMessage/other types have no customer-facing role — treat as
    # assistant context rather than inventing a new enum value.
    return MessageRole.ASSISTANT
