"""Health tool — intentionally non-sensitive and still behind JWT auth.

The middleware authenticates every HTTP request before MCP handling, so this
tool is only reachable with a valid access token. It exposes no system details.
"""

from banking_mcp.server import mcp


@mcp.tool()
def mcp_ping() -> dict[str, str]:
    """Liveness probe for the AhlemBank MCP server."""
    return {"status": "ok", "service": "AhlemBank MCP"}
