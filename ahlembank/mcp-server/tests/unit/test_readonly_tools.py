"""Unit tests for read-only MCP banking tools — no database required.

Services are stubbed where needed; identity gating and error mapping are
exercised for real. DB-backed behavior lives in tests/integration.
"""

from __future__ import annotations

import asyncio
import uuid
from contextlib import contextmanager

import pytest
from mcp.server.mcpserver.exceptions import ToolError

import banking_mcp.tools  # noqa: F401 — registers all tools
from app.banking.accounts.schemas import AccountListResponse
from app.core.exceptions import NotFoundError
from banking_mcp.context import AuthContext, set_auth_context, reset_auth_context
from banking_mcp.server import mcp
from banking_mcp.tools import _common
from banking_mcp.tools.accounts import get_accounts


def _client_ctx() -> AuthContext:
    cid = uuid.uuid4()
    return AuthContext(user_id=uuid.uuid4(), role="BANKING_CLIENT",
                       pdi="PDI-X", customer_id=cid)


def _admin_ctx() -> AuthContext:
    return AuthContext(user_id=uuid.uuid4(), role="BANKING_ADMIN")


def _with_ctx(ctx: AuthContext):
    token = set_auth_context(ctx)
    return token


def test_all_readonly_tools_registered_with_hint():
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    expected = {
        "get_accounts", "get_account_details", "get_account_balance",
        "get_transactions", "get_transaction_details",
        "get_beneficiaries", "get_beneficiary_details",
        "get_transfers", "get_transfer_details",
        "get_cards", "get_card_details",
        "get_disputes", "get_dispute_details",
        "mcp_ping",
    }
    assert expected <= set(tools)
    for name in expected - {"mcp_ping"}:
        ann = tools[name].annotations
        assert getattr(ann, "read_only_hint", None) is True, name


def test_no_forbidden_tools_registered():
    """Phase 5.4 allows the six approved customer mutations; transfer
    confirmation and all administrative decisions must never be exposed."""
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    forbidden = {
        "confirm_transfer", "execute_transfer",
        "approve_card_request", "reject_card_request",
        "approve_dispute", "reject_dispute",
        "approvals_approve", "approvals_reject",
    }
    assert names.isdisjoint(forbidden)


def test_get_accounts_without_context_fails_closed():
    with pytest.raises(ToolError):
        get_accounts()


def test_get_accounts_admin_denied():
    token = _with_ctx(_admin_ctx())
    try:
        with pytest.raises(ToolError, match="retail customers"):
            get_accounts()
    finally:
        reset_auth_context(token)


def test_get_accounts_client_without_customer_denied():
    ctx = AuthContext(user_id=uuid.uuid4(), role="BANKING_CLIENT")
    token = _with_ctx(ctx)
    try:
        with pytest.raises(ToolError):
            get_accounts()
    finally:
        reset_auth_context(token)


def test_get_accounts_returns_service_payload(monkeypatch):
    ctx = _client_ctx()
    token = _with_ctx(ctx)

    @contextmanager
    def fake_db():
        yield object()

    monkeypatch.setattr(_common, "session_scope", lambda: fake_db())
    monkeypatch.setattr(
        "banking_mcp.tools.accounts.AccountService",
        lambda repo: type(
            "S", (), {"list_accounts": lambda self, cid: AccountListResponse(items=[], total=0)}
        )(),
    )
    try:
        result = get_accounts()
        assert result == {"items": [], "total": 0}
    finally:
        reset_auth_context(token)


def test_app_exception_maps_to_tool_error(monkeypatch):
    ctx = _client_ctx()
    token = _with_ctx(ctx)

    @contextmanager
    def fake_db():
        yield object()

    monkeypatch.setattr(_common, "session_scope", lambda: fake_db())
    monkeypatch.setattr(
        "banking_mcp.tools.accounts.AccountService",
        lambda repo: type(
            "S", (), {
                "get_account": lambda self, aid, cid: (_ for _ in ()).throw(
                    NotFoundError("Account not found.")
                )
            }
        )(),
    )
    from banking_mcp.tools.accounts import get_account_details

    try:
        with pytest.raises(ToolError, match="Account not found"):
            get_account_details(uuid.uuid4())
    finally:
        reset_auth_context(token)


def test_customer_db_maps_app_exception(monkeypatch):
    ctx = _client_ctx()
    token = set_auth_context(ctx)

    @contextmanager
    def fake_db():
        yield object()

    monkeypatch.setattr(_common, "session_scope", lambda: fake_db())
    try:
        with pytest.raises(ToolError, match="gone"):
            with _common.customer_db() as (db, cid):
                assert cid == ctx.customer_id
                raise NotFoundError("gone")
        # ContextVar still holds our value after the handled error
        assert _common.get_auth_context().customer_id == ctx.customer_id
    finally:
        reset_auth_context(token)
