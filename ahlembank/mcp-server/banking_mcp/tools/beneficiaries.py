"""Read-only Beneficiaries MCP tools — delegate to BeneficiaryService."""

from __future__ import annotations

import uuid
from typing import Any

from mcp.types import ToolAnnotations

from app.banking.audit.repository import AuditRepository
from app.banking.transfers.repository import BeneficiaryRepository
from app.banking.transfers.service import BeneficiaryService

from banking_mcp.server import mcp
from banking_mcp.tools._common import customer_db, to_json


def _service(db) -> BeneficiaryService:
    return BeneficiaryService(db, BeneficiaryRepository(db), AuditRepository(db))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_beneficiaries() -> dict[str, Any]:
    """List all saved beneficiaries belonging to the authenticated customer."""
    with customer_db() as (db, customer_id):
        return to_json(_service(db).list_beneficiaries(customer_id))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_beneficiary_details(beneficiary_id: uuid.UUID) -> dict[str, Any]:
    """Get details for one beneficiary owned by the authenticated customer."""
    with customer_db() as (db, customer_id):
        return to_json(
            _service(db).get_beneficiary(beneficiary_id, customer_id)
        )
