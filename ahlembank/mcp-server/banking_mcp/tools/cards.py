"""Read-only Cards MCP tools — delegate to CardService.

Card responses are already masked by the backend schema; no block/unblock
tools are exposed (those require administrative approval via REST).
"""

from __future__ import annotations

import uuid
from typing import Any

from mcp.types import ToolAnnotations

from app.banking.audit.repository import AuditRepository
from app.banking.cards.models import CardRequestType
from app.banking.cards.repository import CardRepository
from app.banking.cards.schemas import CardRequestCreateRequest
from app.banking.cards.service import CardService

from banking_mcp.server import mcp
from banking_mcp.tools._common import customer_actor_db, customer_db, to_json


def _service(db) -> CardService:
    return CardService(db, CardRepository(db), AuditRepository(db))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_cards() -> dict[str, Any]:
    """List all cards (masked numbers only) belonging to the customer."""
    with customer_db() as (db, customer_id):
        return to_json(_service(db).list_cards(customer_id))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_card_details(card_id: uuid.UUID) -> dict[str, Any]:
    """Get details for one card owned by the authenticated customer."""
    with customer_db() as (db, customer_id):
        return to_json(_service(db).get_card(card_id, customer_id))


@mcp.tool()
def request_card_action(
    card_id: uuid.UUID,
    request_type: CardRequestType,
    reason: str,
) -> dict[str, Any]:
    """Request to BLOCK or UNBLOCK a card owned by the customer.

    The request is recorded as PENDING_ADMIN_APPROVAL — the card's status is
    NOT changed. A Banking Administrator must approve via the REST API
    before any effect. Only BLOCK and UNBLOCK are accepted.
    """
    with customer_actor_db() as (db, customer_id, actor_user_id):
        payload = CardRequestCreateRequest(
            request_type=request_type, reason=reason
        )
        return to_json(
            _service(db).create_card_request(
                card_id=card_id,
                customer_id=customer_id,
                actor_user_id=actor_user_id,
                payload=payload,
            )
        )
