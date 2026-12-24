"""Read-only Transfers MCP tools — delegate to TransferService.

No prepare/confirm/cancel tools: transfer execution stays on the REST API.
"""

from __future__ import annotations

import uuid
from typing import Any

from decimal import Decimal

from mcp.types import ToolAnnotations

from app.banking.audit.repository import AuditRepository
from app.banking.transfers.models import TransferStatus
from app.banking.transfers.repository import TransferRepository
from app.banking.transfers.schemas import (
    TransferFilterParams,
    TransferPrepareRequest,
)
from app.banking.transfers.service import TransferService

from banking_mcp.server import mcp
from banking_mcp.tools._common import customer_actor_db, customer_db, to_json


def _service(db) -> TransferService:
    return TransferService(db, TransferRepository(db), AuditRepository(db))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_transfers(
    source_account_id: uuid.UUID | None = None,
    beneficiary_id: uuid.UUID | None = None,
    status: TransferStatus | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """List paginated transfers owned by the authenticated customer.

    Optional filters: source account, beneficiary, transfer status, and
    pagination. Read-only — transfers cannot be created or executed here.
    """
    with customer_db() as (db, customer_id):
        filters = TransferFilterParams(
            source_account_id=source_account_id,
            beneficiary_id=beneficiary_id,
            status=status,
            page=page,
            page_size=page_size,
        )
        return to_json(_service(db).list_transfers(customer_id, filters))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_transfer_details(transfer_id: uuid.UUID) -> dict[str, Any]:
    """Get full details for one transfer owned by the authenticated customer."""
    with customer_db() as (db, customer_id):
        return to_json(_service(db).get_transfer(transfer_id, customer_id))


@mcp.tool()
def prepare_transfer(
    source_account_id: uuid.UUID,
    beneficiary_id: uuid.UUID,
    amount: Decimal,
    currency: str = "TND",
    description: str | None = None,
    idempotency_key: str | None = None,
) -> dict[str, Any]:
    """Prepare a transfer for later explicit customer confirmation.

    This does NOT move any funds — the transfer stays in
    PENDING_CLIENT_CONFIRMATION until the customer confirms via the
    authenticated REST API. Confirming is intentionally not available here.
    """
    with customer_actor_db() as (db, customer_id, actor_user_id):
        payload = TransferPrepareRequest(
            source_account_id=source_account_id,
            beneficiary_id=beneficiary_id,
            amount=amount,
            currency=currency,
            description=description,
            idempotency_key=idempotency_key,
        )
        return to_json(
            _service(db).prepare_transfer(
                customer_id=customer_id,
                actor_user_id=actor_user_id,
                payload=payload,
            )
        )


@mcp.tool()
def cancel_transfer(transfer_id: uuid.UUID) -> dict[str, Any]:
    """Cancel a transfer owned by the customer when its state allows it.

    Fails for transfers already confirmed, executed, or otherwise past the
    cancellable states (enforced by the backend state machine).
    """
    with customer_actor_db() as (db, customer_id, actor_user_id):
        return to_json(
            _service(db).cancel_transfer(
                transfer_id=transfer_id,
                customer_id=customer_id,
                actor_user_id=actor_user_id,
            )
        )
