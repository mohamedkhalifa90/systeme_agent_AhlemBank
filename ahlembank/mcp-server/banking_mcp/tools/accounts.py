"""Read-only Accounts MCP tools — delegate to AccountService unchanged."""

from __future__ import annotations

import uuid
from typing import Any

from mcp.types import ToolAnnotations

from app.banking.accounts.repository import AccountRepository
from app.banking.accounts.service import AccountService

from banking_mcp.server import mcp
from banking_mcp.tools._common import customer_db, to_json


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_accounts() -> dict[str, Any]:
    """List all bank accounts belonging to the authenticated customer."""
    with customer_db() as (db, customer_id):
        return to_json(
            AccountService(AccountRepository(db)).list_accounts(customer_id)
        )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_account_details(account_id: uuid.UUID) -> dict[str, Any]:
    """Get full details for one account owned by the authenticated customer."""
    with customer_db() as (db, customer_id):
        return to_json(
            AccountService(AccountRepository(db)).get_account(
                account_id, customer_id
            )
        )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_account_balance(account_id: uuid.UUID) -> dict[str, Any]:
    """Get the current balance and currency of an owned account."""
    with customer_db() as (db, customer_id):
        return to_json(
            AccountService(AccountRepository(db)).get_account_balance(
                account_id, customer_id
            )
        )
