"""Read-only Transactions MCP tools — delegate to TransactionService."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from mcp.types import ToolAnnotations

from app.banking.transactions.models import TransactionStatus, TransactionType
from app.banking.transactions.repository import TransactionRepository
from app.banking.transactions.schemas import TransactionFilterParams
from app.banking.transactions.service import TransactionService

from banking_mcp.server import mcp
from banking_mcp.tools._common import customer_db, to_json


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_transactions(
    account_id: uuid.UUID | None = None,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    transaction_type: TransactionType | None = None,
    transaction_status: TransactionStatus | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict[str, Any]:
    """List paginated transactions on the authenticated customer's accounts.

    Optional filters: account_id, date range (ISO datetimes), transaction
    type/status, and pagination. Only the caller's own transactions are
    returned — ownership is enforced by the backend service.
    """
    with customer_db() as (db, customer_id):
        filters = TransactionFilterParams(
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            transaction_type=transaction_type,
            transaction_status=transaction_status,
            page=page,
            page_size=page_size,
        )
        return to_json(
            TransactionService(TransactionRepository(db)).list_transactions(
                customer_id, filters
            )
        )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_transaction_details(transaction_id: uuid.UUID) -> dict[str, Any]:
    """Get full details for one transaction owned by the customer."""
    with customer_db() as (db, customer_id):
        return to_json(
            TransactionService(TransactionRepository(db)).get_transaction(
                transaction_id, customer_id
            )
        )
