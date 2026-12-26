"""Phase 7.2 unit tests — Conversations service, schemas, DB↔LangChain mapping.

In-memory fake repositories; no live DB, no credentials.
"""

from __future__ import annotations

import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app.core.model_registry  # noqa: F401 — resolve ORM relationships

from app.core.exceptions import NotFoundError, ValidationError
from app.memory.short_term.mapping import (
    role_for_base_message,
    to_base_message,
    to_base_messages,
)
from app.memory.short_term.models import Conversation, Message, MessageRole
from app.memory.short_term.schemas import ConversationCreateRequest
from app.memory.short_term.service import (
    ConversationService,
    message_from_turn,
)

NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
CUST_A = uuid.uuid4()
CUST_B = uuid.uuid4()


# ---------- Fakes ----------


class _FakeDB:
    def flush(self):
        pass

    def commit(self):
        pass

    def rollback(self):
        pass

    def refresh(self, obj):
        if getattr(obj, "created_at", None) is None:
            obj.created_at = NOW
            obj.updated_at = NOW
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()


class _FakeConvRepo:
    def __init__(self):
        self.items: dict[uuid.UUID, Conversation] = {}

    def list_for_customer(self, customer_id, *, page, page_size):
        owned = [c for c in self.items.values()
                 if c.customer_id == customer_id]
        owned.sort(key=lambda c: (c.created_at or NOW, c.id), reverse=True)
        total = len(owned)
        start = (page - 1) * page_size
        return owned[start:start + page_size], total

    def get_by_id_for_customer(self, conversation_id, customer_id):
        c = self.items.get(conversation_id)
        if c is not None and c.customer_id == customer_id:
            return c
        return None

    def add(self, conversation):
        if conversation.id is None:
            conversation.id = uuid.uuid4()
        self.items[conversation.id] = conversation
        return conversation

    def delete(self, conversation):
        self.items.pop(conversation.id, None)


class _FakeMsgRepo:
    def __init__(self):
        self.items: list[Message] = []

    def list_for_conversation(self, conversation_id, *, limit=None):
        msgs = [m for m in self.items
                if m.conversation_id == conversation_id]
        msgs.sort(key=lambda m: (m.created_at or NOW, str(m.id)))
        return msgs[:limit] if limit else msgs

    def add(self, message):
        self.items.append(message)
        return message


def _service():
    conv_repo = _FakeConvRepo()
    msg_repo = _FakeMsgRepo()
    svc = ConversationService(_FakeDB(), conv_repo, msg_repo)
    return svc, conv_repo, msg_repo


def _conversation(customer_id=CUST_A, title="Test"):
    c = Conversation(id=uuid.uuid4(), customer_id=customer_id, title=title)
    c.created_at = NOW
    c.updated_at = NOW
    return c


# ---------- Mapping DB ↔ LangChain ----------


def test_to_base_message_roles():
    base = {r: _msg(r) for r in MessageRole}
    assert isinstance(to_base_message(base[MessageRole.USER]), HumanMessage)
    assert isinstance(to_base_message(base[MessageRole.ASSISTANT]), AIMessage)
    assert isinstance(to_base_message(base[MessageRole.SYSTEM]), SystemMessage)


def _msg(role):
    m = Message(
        id=uuid.uuid4(), conversation_id=uuid.uuid4(),
        role=role, content="hello",
    )
    m.created_at = NOW
    return m


def test_to_base_messages_preserves_order_and_content():
    msgs = [_msg(MessageRole.USER), _msg(MessageRole.ASSISTANT)]
    out = to_base_messages(msgs)
    assert [type(m) for m in out] == [HumanMessage, AIMessage]
    assert all(m.content == "hello" for m in out)


def test_role_for_base_message_roundtrip():
    assert role_for_base_message(HumanMessage(content="x")) == MessageRole.USER
    assert role_for_base_message(AIMessage(content="x")) == MessageRole.ASSISTANT
    assert role_for_base_message(SystemMessage(content="x")) == MessageRole.SYSTEM


# ---------- Service: create / list ----------


def test_create_conversation_default_title():
    svc, repo, _ = _service()
    out = svc.create_conversation(
        customer_id=CUST_A, payload=ConversationCreateRequest())
    assert out.title == "New conversation"
    assert out.id in repo.items
    assert repo.items[out.id].customer_id == CUST_A


def test_create_conversation_custom_title_and_blank_fallback():
    svc, _, _ = _service()
    named = svc.create_conversation(
        customer_id=CUST_A,
        payload=ConversationCreateRequest(title="  Mes comptes  "))
    assert named.title == "Mes comptes"
    blank = svc.create_conversation(
        customer_id=CUST_A, payload=ConversationCreateRequest(title="   "))
    assert blank.title == "New conversation"


def test_list_conversations_pagination_and_isolation():
    svc, repo, _ = _service()
    for i in range(3):
        repo.items[uuid.uuid4()] = _conversation(CUST_A, f"c{i}")
    repo.items[uuid.uuid4()] = _conversation(CUST_B, "other")

    page1 = svc.list_conversations(CUST_A, page=1, page_size=2)
    assert page1.total == 3
    assert len(page1.items) == 2
    assert page1.total_pages == 2
    page2 = svc.list_conversations(CUST_A, page=2, page_size=2)
    assert len(page2.items) == 1
    # customer B sees only their own
    other = svc.list_conversations(CUST_B, page=1, page_size=20)
    assert other.total == 1
    assert other.items[0].title == "other"


# ---------- Service: messages + ownership ----------


def test_get_messages_returns_chronological_history():
    svc, repo, msg_repo = _service()
    conv = _conversation()
    repo.items[conv.id] = conv
    for i, (role, content) in enumerate(
            ((MessageRole.USER, "first"), (MessageRole.ASSISTANT, "second"))):
        msg = _msg_with(conv.id, role, content)
        msg.created_at = NOW.replace(microsecond=i)
        msg_repo.add(msg)

    out = svc.get_messages(
        conversation_id=conv.id, customer_id=CUST_A)
    assert out.total == 2
    assert [m.content for m in out.items] == ["first", "second"]
    assert out.items[0].role == MessageRole.USER


def test_get_messages_foreign_conversation_404():
    svc, repo, _ = _service()
    conv = _conversation(customer_id=CUST_B)
    repo.items[conv.id] = conv
    with pytest.raises(NotFoundError):
        svc.get_messages(conversation_id=conv.id, customer_id=CUST_A)


def test_delete_conversation_cascades_and_isolates():
    svc, repo, msg_repo = _service()
    conv = _conversation()
    repo.items[conv.id] = conv
    msg_repo.add(_msg_with(conv.id, MessageRole.USER, "hi"))

    svc.delete_conversation(conversation_id=conv.id, customer_id=CUST_A)
    assert conv.id not in repo.items
    # foreign delete → 404, nothing removed
    conv2 = _conversation(customer_id=CUST_B)
    repo.items[conv2.id] = conv2
    with pytest.raises(NotFoundError):
        svc.delete_conversation(conversation_id=conv2.id, customer_id=CUST_A)
    assert conv2.id in repo.items


def _msg_with(conversation_id, role, content):
    m = Message(
        id=uuid.uuid4(), conversation_id=conversation_id,
        role=role, content=content,
    )
    m.created_at = NOW
    return m


# ---------- message_from_turn helper ----------


def test_message_from_turn_builds_row_and_rejects_blank():
    cid = uuid.uuid4()
    msg = message_from_turn(
        conversation_id=cid, role=MessageRole.USER, content="  salut  ")
    assert msg.conversation_id == cid
    assert msg.role == MessageRole.USER
    assert msg.content == "salut"
    with pytest.raises(ValidationError):
        message_from_turn(
            conversation_id=cid, role=MessageRole.USER, content="   ")
