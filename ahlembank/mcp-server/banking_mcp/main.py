"""ASGI entrypoint for the AhlemBank Banking MCP Server.

Run with:  uvicorn banking_mcp.main:app --host 127.0.0.1 --port 8001
All HTTP traffic is authenticated by JWTAuthMiddleware before reaching MCP.
"""

from __future__ import annotations

from banking_mcp import tools  # noqa: F401  (registers tools)
from banking_mcp.auth import JWTAuthMiddleware
from banking_mcp.config import get_settings
from banking_mcp.server import mcp


def create_app():
    """Build the authenticated ASGI application wrapping FastMCP."""
    inner = mcp.streamable_http_app()
    return JWTAuthMiddleware(inner, settings=get_settings())


app = create_app()


if __name__ == "__main__":
    import uvicorn

    settings = get_settings()
    uvicorn.run(
        "banking_mcp.main:app",
        host=settings.APP_HOST,
        port=8001,
        reload=False,
    )
