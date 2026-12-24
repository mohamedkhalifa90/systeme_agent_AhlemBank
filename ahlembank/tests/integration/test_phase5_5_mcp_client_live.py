"""Phase 5.5 live integration test — real MCP Server over Streamable HTTP.

Runs only when BOTH are provided:
  MCP_TEST_URL    — e.g. http://127.0.0.1:8001/mcp  (uvicorn banking_mcp.main:app)
  MCP_TEST_TOKEN  — a valid BANKING_CLIENT access JWT for that server

No mocks: exercises the real MCP SDK client → HTTP → JWT middleware → tool.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[2] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.mcp.client import BankingMcpClient, McpAuthError, McpToolError

MCP_TEST_URL = os.getenv("MCP_TEST_URL")
MCP_TEST_TOKEN = os.getenv("MCP_TEST_TOKEN")

pytestmark = pytest.mark.skipif(
    not (MCP_TEST_URL and MCP_TEST_TOKEN),
    reason="MCP_TEST_URL / MCP_TEST_TOKEN not set; skipping live MCP server test.",
)


def test_live_list_tools_and_ping():
    async def main():
        client = BankingMcpClient(MCP_TEST_URL, timeout=10.0)
        tools = await client.list_tools(access_token=MCP_TEST_TOKEN)
        names = {t.name for t in tools}
        assert "mcp_ping" in names
        assert "get_accounts" in names
        result = await client.call_tool(
            access_token=MCP_TEST_TOKEN, name="mcp_ping", arguments={}
        )
        assert result["is_error"] is False
        assert result["structured"] == {
            "status": "ok", "service": "AhlemBank MCP"
        }

    asyncio.run(main())


def test_live_bad_token_rejected():
    async def main():
        client = BankingMcpClient(MCP_TEST_URL, timeout=10.0)
        with pytest.raises(McpAuthError):
            await client.list_tools(access_token="invalid.token.here")

    asyncio.run(main())


def test_live_unknown_tool_error():
    async def main():
        client = BankingMcpClient(MCP_TEST_URL, timeout=10.0)
        try:
            out = await client.call_tool(
                access_token=MCP_TEST_TOKEN,
                name="definitely_not_a_tool",
                arguments={},
            )
            # Server may report tool-level errors as is_error results
            assert out["is_error"] is True
        except McpToolError:
            pass  # or as a protocol-level error — both are safe outcomes

    asyncio.run(main())
