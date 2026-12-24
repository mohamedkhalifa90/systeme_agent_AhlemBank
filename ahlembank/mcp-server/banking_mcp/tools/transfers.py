"""Read-only Transfers MCP tools — delegate to TransferService.

No prepare/confirm/cancel tools: transfer execution stays on the REST API.
"""

from __future__ import annotations

import uuid
from typing import Any

from mcp.types import ToolAnnotations

from app.banking.audit.repository import AuditRepository
from app.banking.transfers.models import TransferStatus
from app.banking.transfers.repository import TransferRepository
from app.banking.transfers.schemas import TransferFilterParams
from app.banking.transfers.service import TransferService

from banking_mcp.server import mcp
from banking_mcp.tools._common import customer_db, to_json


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
