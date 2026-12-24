"""Unit tests for state-changing MCP tools — no database required.

Covers registration, identity gating, payload validation mapping, and the
security invariants (no confirm_transfer, no admin tools). DB-backed behavior
lives in tests/integration/test_write_tools_db.py.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import contextmanager
from decimal import Decimal

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import banking_mcp.tools  # noqa: F401 — registers all tools
from banking_mcp.context import AuthContext, reset_auth_context, set_auth_context
from banking_mcp.server import mcp
from banking_mcp.tools import _common
from banking_mcp.tools.beneficiaries import create_beneficiary, delete_beneficiary
from banking_mcp.tools.cards import request_card_action
from banking_mcp.tools.disputes import create_dispute
from banking_mcp.tools.transfers import cancel_transfer, prepare_transfer

WRITE_TOOLS = {
    "create_beneficiary", "delete_beneficiary",
    "prepare_transfer", "cancel_transfer",
    "request_card_action", "create_dispute",
}

FORBIDDEN = {
    "confirm_transfer", "execute_transfer",
    "approve_card_request", "reject_card_request",
    "approve_dispute", "reject_dispute",
    "approvals_approve", "approvals_reject",
}


def _client_ctx() -> AuthContext:
    return AuthContext(
        user_id=uuid.uuid4(), role="BANKING_CLIENT",
        pdi="PDI-X", customer_id=uuid.uuid4(),
    )


def _admin_ctx() -> AuthContext:
    return AuthContext(user_id=uuid.uuid4(), role="BANKING_ADMIN")


def _patch_db(monkeypatch):
    @contextmanager
    def fake_scope():
        yield object()

    monkeypatch.setattr(_common, "session_scope", fake_scope)


def test_write_tools_registered_and_forbidden_absent():
    tools = {t.name for t in asyncio.run(mcp.list_tools())}
    assert WRITE_TOOLS <= tools
    assert tools.isdisjoint(FORBIDDEN)
    # read tools still present
    assert {"get_accounts", "get_transfers", "mcp_ping"} <= tools


def test_write_tools_not_marked_read_only():
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    for name in WRITE_TOOLS:
        ann = tools[name].annotations
        assert not (ann and getattr(ann, "read_only_hint", False)), name


@pytest.mark.parametrize("fn,args", [
    (create_beneficiary, dict(name="X", bank_name="B", account_number="1")),
    (delete_beneficiary, dict(beneficiary_id=uuid.uuid4())),
    (prepare_transfer, dict(
        source_account_id=uuid.uuid4(), beneficiary_id=uuid.uuid4(),
        amount=Decimal("10"),
    )),
    (cancel_transfer, dict(transfer_id=uuid.uuid4())),
    (request_card_action, dict(
        card_id=uuid.uuid4(), request_type="BLOCK", reason="lost card",
    )),
    (create_dispute, dict(
        transaction_id=uuid.uuid4(), reason="r", description="d",
    )),
])
def test_write_tools_fail_closed_without_context(fn, args):
    with pytest.raises(ToolError):
        fn(**args)


def test_write_tool_admin_denied(monkeypatch):
    token = set_auth_context(_admin_ctx())
    _patch_db(monkeypatch)
    try:
        with pytest.raises(ToolError, match="retail customers"):
            delete_beneficiary(uuid.uuid4())
    finally:
        reset_auth_context(token)


def test_create_beneficiary_blank_name_is_tool_error(monkeypatch):
    token = set_auth_context(_client_ctx())
    _patch_db(monkeypatch)
    try:
        with pytest.raises(ToolError, match="Invalid parameters"):
            create_beneficiary(name="   ", bank_name="B", account_number="1")
    finally:
        reset_auth_context(token)


def test_prepare_transfer_bad_amount_is_tool_error(monkeypatch):
    token = set_auth_context(_client_ctx())
    _patch_db(monkeypatch)
    try:
        with pytest.raises(ToolError):
            prepare_transfer(
                source_account_id=uuid.uuid4(),
                beneficiary_id=uuid.uuid4(),
                amount=Decimal("-5"),
            )
    finally:
        reset_auth_context(token)


def test_request_card_action_invalid_type_rejected_by_schema():
    # CardRequestType only allows BLOCK/UNBLOCK — a bad value fails enum coercion
    from app.banking.cards.models import CardRequestType

    with pytest.raises(ValueError):
        CardRequestType("DELETE_CARD")
