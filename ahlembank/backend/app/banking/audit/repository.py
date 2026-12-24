"""SQLAlchemy 2.0 append-only repository for AuditLog records.

Pure data access layer: no business rules and no FastAPI/HTTP dependencies.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.banking.audit.models import AuditLog


class AuditRepository:
    """Append-only persistence helper for AuditLog entries."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def record(
        self,
        *,
        actor_user_id: uuid.UUID | None,
        action: str,
        entity_type: str,
        entity_id: str,
        details: dict[str, Any] | None = None,
    ) -> AuditLog:
        """Add an AuditLog entry to the current transaction (caller controls commit)."""
        entry = AuditLog(
            actor_user_id=actor_user_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details=details,
        )
        self._db.add(entry)
        return entry
