"""Read-only Beneficiaries MCP tools — delegate to BeneficiaryService."""

from __future__ import annotations

import uuid
from typing import Any

from mcp.types import ToolAnnotations

from app.banking.audit.repository import AuditRepository
from app.banking.transfers.repository import BeneficiaryRepository
from app.banking.transfers.schemas import BeneficiaryCreateRequest
from app.banking.transfers.service import BeneficiaryService

from banking_mcp.server import mcp
from banking_mcp.tools._common import customer_actor_db, customer_db, to_json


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


@mcp.tool()
def create_beneficiary(
    name: str,
    bank_name: str,
    account_number: str,
    is_internal: bool = False,
    internal_account_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Register a new transfer beneficiary for the authenticated customer.

    For internal beneficiaries, internal_account_id must reference an active
    account owned by the customer. Duplicate beneficiaries are rejected.
    """
    with customer_actor_db() as (db, customer_id, actor_user_id):
        payload = BeneficiaryCreateRequest(
            name=name,
            bank_name=bank_name,
            account_number=account_number,
            is_internal=is_internal,
            internal_account_id=internal_account_id,
        )
        return to_json(
            _service(db).create_beneficiary(
                customer_id=customer_id,
                actor_user_id=actor_user_id,
                payload=payload,
            )
        )


@mcp.tool(annotations=ToolAnnotations(destructiveHint=True))
def delete_beneficiary(beneficiary_id: uuid.UUID) -> dict[str, Any]:
    """Delete a beneficiary owned by the customer.

    Fails if the beneficiary is referenced by existing transfers.
    """
    with customer_actor_db() as (db, customer_id, actor_user_id):
        _service(db).delete_beneficiary(
            beneficiary_id=beneficiary_id,
            customer_id=customer_id,
            actor_user_id=actor_user_id,
        )
        return {"deleted": True, "beneficiary_id": str(beneficiary_id)}
