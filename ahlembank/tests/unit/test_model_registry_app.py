"""Regression: all SQLAlchemy models must be registered before the app
serves ORM queries (Phase 6.7 login failure — Customer.conversations).

Importing app.main must transitively import app.core.model_registry so
every string relationship target exists when mappers configure.
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def test_all_models_registered():
    from app.core.model_registry import REGISTERED_MODELS

    assert len(REGISTERED_MODELS) == 15
    names = {m.__name__ for m in REGISTERED_MODELS}
    assert {"Conversation", "Message", "Customer", "User"} <= names


def test_configure_mappers_resolves_all_relationships():
    """configure_mappers() raises InvalidRequestError if any relationship
    target (e.g. Conversation) was never imported."""
    import app.main  # noqa: F401 — full application import path
    from sqlalchemy.orm import configure_mappers

    configure_mappers()  # must not raise


def test_customer_conversations_relationship_resolves():
    import app.main  # noqa: F401
    from sqlalchemy.orm import configure_mappers

    configure_mappers()
    from app.identity.models import Customer
    from app.memory.short_term.models import Conversation

    rel = Customer.__mapper__.relationships["conversations"]
    assert rel.mapper.class_ is Conversation
