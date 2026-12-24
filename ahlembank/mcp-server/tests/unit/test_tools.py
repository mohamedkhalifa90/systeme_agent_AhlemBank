"""Tool registration and schema sanity tests."""

from __future__ import annotations

import banking_mcp.tools  # noqa: F401 — triggers registration
from banking_mcp.server import mcp


def test_ping_tool_registered():
    # FastMCP exposes registered tools via the tool manager
    manager = getattr(mcp, "_tool_manager", None)
    assert manager is not None, "FastMCP tool manager not found"
    names = [t.name for t in manager.list_tools()]
    assert "mcp_ping" in names


def test_ping_tool_returns_non_sensitive_payload():
    from banking_mcp.tools.health import mcp_ping

    result = mcp_ping()
    assert result["status"] == "ok"
    # No internals: no host, port, paths, versions, or user data
    assert set(result) <= {"status", "service"}
