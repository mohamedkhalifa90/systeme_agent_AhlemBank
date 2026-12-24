"""Read-only Disputes MCP tools — delegate to DisputeService.

No dispute-creation tool: filing a dispute stays on the REST API.
"""

from __future__ import annotations

import uuid
from typing import Any

from mcp.types import ToolAnnotations

from app.banking.audit.repository import AuditRepository
from app.banking.disputes.models import DisputeStatus
from app.banking.disputes.repository import DisputeRepository
from app.banking.disputes.schemas import DisputeFilterParams
from app.banking.disputes.service import DisputeService

from banking_mcp.server import mcp
from banking_mcp.tools._common import customer_db, to_json


def _service(db) -> DisputeService:
    return DisputeService(db, DisputeRepository(db), AuditRepository(db))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_disputes(
    transaction_id: uuid.UUID | None = None,
    status: DisputeStatus | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """List paginated disputes belonging to the authenticated customer.

    Optional filters: related transaction, dispute status, and pagination.
    Read-only — disputes cannot be filed or resolved here.
    """
    with customer_db() as (db, customer_id):
        filters = DisputeFilterParams(
            transaction_id=transaction_id,
            status=status,
            page=page,
            page_size=page_size,
        )
        return to_json(_service(db).list_disputes(customer_id, filters))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_dispute_details(dispute_id: uuid.UUID) -> dict[str, Any]:
    """Get full details for one dispute owned by the authenticated customer."""
    with customer_db() as (db, customer_id):
        return to_json(_service(db).get_dispute(dispute_id, customer_id))
