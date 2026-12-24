"""Unit tests for app.mcp.client — BankingMcpClient (Phase 5.5).

Transport (streamable_http_client + ClientSession + httpx2.AsyncClient) is
mocked; these tests verify token propagation, isolation, result serialization,
and error mapping without any network or database.
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from app.core.config import Settings
from app.core.exceptions import ServiceUnavailableError
from app.mcp import client as client_mod
from app.mcp.client import (
    BankingMcpClient,
    McpAuthError,
    McpToolError,
    McpUnavailableError,
)


# ---------- Fakes ----------


class FakeAsyncClient:
    """Stand-in for httpx2.AsyncClient recording init kwargs."""

    instances: list["FakeAsyncClient"] = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        FakeAsyncClient.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        return False


transport_closed = False


class FakeSession:
    """Stand-in for mcp.ClientSession."""

    instances: list["FakeSession"] = []
    list_tools_result = None
    call_tool_result = None
    call_tool_error: Exception | None = None

    def __init__(self, read, write):
        self.initialized = False
        self.closed = False
        FakeSession.instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True
        return False

    async def initialize(self):
        self.initialized = True

    async def list_tools(self, **kwargs):
        if isinstance(self.list_tools_result, Exception):
            raise self.list_tools_result
        return self.list_tools_result

    async def call_tool(self, name, arguments=None, **kwargs):
        if self.call_tool_error is not None:
            raise self.call_tool_error
        return self.call_tool_result


@pytest.fixture()
def fake_transport(monkeypatch):
    FakeAsyncClient.instances.clear()
    FakeSession.instances.clear()
    global transport_closed
    transport_closed = False
    FakeSession.list_tools_result = None
    FakeSession.call_tool_result = None
    FakeSession.call_tool_error = None

    monkeypatch.setattr(client_mod.httpx2, "AsyncClient", FakeAsyncClient)
    monkeypatch.setattr(client_mod, "ClientSession", FakeSession)

    @asynccontextmanager
    async def fake_streamable(url, http_client=None, **kwargs):
        global transport_closed
        assert http_client is not None
        try:
            yield (object(), object(), lambda: "test-session-id")
        finally:
            transport_closed = True

    monkeypatch.setattr(client_mod, "streamable_http_client", fake_streamable)
    return FakeSession


def _client() -> BankingMcpClient:
    return BankingMcpClient("http://mcp.test:8001/mcp", timeout=5.0)


def _settings(**overrides) -> Settings:
    base = dict(
        JWT_SECRET_KEY="x" * 32,
        MCP_SERVER_URL="http://mcp.test:8001/mcp",
    )
    base.update(overrides)
    return Settings(**base)


# ---------- Configuration ----------


def test_from_settings_requires_url():
    with pytest.raises(ServiceUnavailableError):
        BankingMcpClient.from_settings(_settings(MCP_SERVER_URL=None))


def test_from_settings_builds_client():
    c = BankingMcpClient.from_settings(_settings())
    assert c._base_url == "http://mcp.test:8001/mcp"


# ---------- Token handling ----------


def test_empty_token_rejected_before_connect():
    async def main():
        with pytest.raises(McpAuthError):
            await _client().list_tools(access_token="  ")

    asyncio.run(main())


def test_bearer_token_propagated(fake_transport):
    token = "header.payload.sig"
    fake_transport.list_tools_result = ListToolsResult(tools=[])

    async def main():
        await _client().list_tools(access_token=token)

    asyncio.run(main())
    http = FakeAsyncClient.instances[0]
    assert http.kwargs["headers"]["Authorization"] == f"Bearer {token}"
    assert http.closed is True
    assert transport_closed is True
    assert FakeSession.instances[0].closed is True
    assert FakeSession.instances[0].initialized is True


def test_no_token_stored_on_client_instance():
    c = _client()
    assert not hasattr(c, "access_token") and not hasattr(c, "token")


# ---------- Tool discovery ----------


def test_list_tools_returns_server_tools(fake_transport):
    fake_transport.list_tools_result = ListToolsResult(
        tools=[Tool(name="get_accounts", inputSchema={"type": "object"})]
    )

    async def main():
        tools = await _client().list_tools(access_token="t")
        assert [t.name for t in tools] == ["get_accounts"]

    asyncio.run(main())


# ---------- Tool invocation ----------


def test_call_tool_returns_structured_result(fake_transport):
    fake_transport.call_tool_result = CallToolResult(
        content=[TextContent(type="text", text='{"items": []}')],
        isError=False,
        structuredContent={"items": []},
    )

    async def main():
        out = await _client().call_tool(
            access_token="t", name="get_accounts", arguments={}
        )
        assert out["is_error"] is False
        assert out["structured"] == {"items": []}
        assert out["content"][0]["text"] == '{"items": []}'
        assert "request_id" in out

    asyncio.run(main())


def test_call_tool_tool_error_returned_not_raised(fake_transport):
    fake_transport.call_tool_result = CallToolResult(
        content=[TextContent(type="text", text="Account not found.")],
        isError=True,
    )

    async def main():
        out = await _client().call_tool(
            access_token="t", name="get_account_details",
            arguments={"account_id": str(uuid.uuid4())},
        )
        assert out["is_error"] is True

    asyncio.run(main())


def test_call_tool_unexpected_result_type(fake_transport):
    fake_transport.call_tool_result = ListToolsResult(tools=[])

    async def main():
        with pytest.raises(McpToolError, match="unexpected result"):
            await _client().call_tool(access_token="t", name="x")

    asyncio.run(main())


# ---------- Error mapping ----------


def _raise_http_status(status: int):
    request = httpx2.Request("POST", "http://mcp.test/mcp")
    response = httpx2.Response(status, request=request)
    return httpx2.HTTPStatusError("err", request=request, response=response)


def test_http_401_maps_to_auth_error(fake_transport, monkeypatch):
    @asynccontextmanager
    async def boom(url, http_client=None, **kw):
        raise _raise_http_status(401)
        yield  # pragma: no cover

    monkeypatch.setattr(client_mod, "streamable_http_client", boom)

    async def main():
        with pytest.raises(McpAuthError):
            await _client().list_tools(access_token="bad")

    asyncio.run(main())


def test_http_500_maps_to_unavailable(fake_transport, monkeypatch):
    @asynccontextmanager
    async def boom(url, http_client=None, **kw):
        raise _raise_http_status(500)
        yield  # pragma: no cover

    monkeypatch.setattr(client_mod, "streamable_http_client", boom)

    async def main():
        with pytest.raises(McpUnavailableError):
            await _client().list_tools(access_token="t")

    asyncio.run(main())


def test_connect_error_maps_to_unavailable(fake_transport, monkeypatch):
    @asynccontextmanager
    async def boom(url, http_client=None, **kw):
        raise httpx2.ConnectError("refused")
        yield  # pragma: no cover

    monkeypatch.setattr(client_mod, "streamable_http_client", boom)

    async def main():
        with pytest.raises(McpUnavailableError):
            await _client().call_tool(access_token="t", name="get_accounts")

    asyncio.run(main())


def test_timeout_maps_to_unavailable(fake_transport, monkeypatch):
    @asynccontextmanager
    async def boom(url, http_client=None, **kw):
        raise httpx2.ReadTimeout("slow")
        yield  # pragma: no cover

    monkeypatch.setattr(client_mod, "streamable_http_client", boom)

    async def main():
        with pytest.raises(McpUnavailableError):
            await _client().list_tools(access_token="t")

    asyncio.run(main())


def test_mcp_protocol_error_maps_to_tool_error(fake_transport):
    fake_transport.list_tools_result = MCPError(-32603, "bad response")

    async def main():
        with pytest.raises(McpToolError):
            await _client().list_tools(access_token="t")

    asyncio.run(main())


# ---------- Concurrent token isolation ----------


def test_concurrent_calls_use_distinct_tokens(fake_transport):
    fake_transport.list_tools_result = ListToolsResult(tools=[])
    token_a, token_b = "token-A", "token-B"

    async def main():
        await asyncio.gather(
            _client().list_tools(access_token=token_a),
            _client().list_tools(access_token=token_b),
        )

    asyncio.run(main())
    auths = [i.kwargs["headers"]["Authorization"] for i in FakeAsyncClient.instances]
    assert auths == [f"Bearer {token_a}", f"Bearer {token_b}"]
