"""MCP Client for the AhlemBank Banking MCP Server (Phase 5.5).

Stateless client over Streamable HTTP. Each operation opens a short-lived
session: connect → initialize → call → close. The caller's JWT access token
is placed on a per-call httpx2.AsyncClient — it is never stored on the client,
never shared across requests, and refresh tokens are never used.

This module contains NO banking business logic and NO database access; it is
a thin transport/auth adapter for the Coordinator Agent (LangGraph, later
phase) to discover and invoke MCP tools.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, ListToolsResult, Tool

from app.core.config import Settings, get_settings
from app.core.exceptions import ServiceUnavailableError


class McpClientError(Exception):
    """Base error for MCP client failures. Message is safe to surface."""


class McpUnavailableError(McpClientError):
    """MCP server unreachable, timed out, or returned a transport error."""


class McpAuthError(McpClientError):
    """The access token was rejected by the MCP server (401/403)."""


class McpToolError(McpClientError):
    """Tool not found or the tool reported an execution error."""


class BankingMcpClient:
    """Reusable client for the AhlemBank Banking MCP Server.

    Usage::

        client = BankingMcpClient.from_settings()
        tools = await client.list_tools(access_token=token)
        result = await client.call_tool(access_token=token, name="get_accounts")
    """

    def __init__(self, base_url: str, *, timeout: float = 10.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "BankingMcpClient":
        """Build a client from application settings; fails closed if unset."""
        settings = settings or get_settings()
        if not settings.MCP_SERVER_URL:
            raise ServiceUnavailableError(
                "MCP server URL is not configured (MCP_SERVER_URL)."
            )
        return cls(
            settings.MCP_SERVER_URL,
            timeout=settings.MCP_CLIENT_TIMEOUT_SECONDS,
        )

    @asynccontextmanager
    async def session(self, access_token: str) -> AsyncIterator[ClientSession]:
        """Open an authenticated MCP session for one logical operation.

        The Bearer token lives only on this call's HTTP client and is closed
        with the session — nothing is retained between calls.
        """
        if not access_token or not access_token.strip():
            raise McpAuthError("A valid access token is required.")

        headers = {"Authorization": f"Bearer {access_token.strip()}"}
        try:
            async with httpx2.AsyncClient(
                headers=headers,
                timeout=httpx2.Timeout(self._timeout),
            ) as http_client:
                async with streamable_http_client(
                    self._base_url, http_client=http_client
                ) as streams:
                    # mcp==2.3.0 yields (read_stream, write_stream); the
                    # session lifecycle (initialize header, DELETE on close)
                    # is owned internally by StreamableHTTPTransport.
                    read_stream, write_stream = streams
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        yield session
        except McpAuthError:
            raise
        except httpx2.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (401, 403):
                raise McpAuthError(
                    "MCP server rejected the access token."
                ) from exc
            raise McpUnavailableError(
                f"MCP server returned HTTP {status}."
            ) from exc
        except (httpx2.ConnectError, httpx2.ConnectTimeout,
                httpx2.ReadTimeout, httpx2.WriteTimeout,
                httpx2.PoolTimeout, httpx2.TimeoutException) as exc:
            raise McpUnavailableError(
                "MCP server is unreachable or timed out."
            ) from exc
        except httpx2.HTTPError as exc:
            raise McpUnavailableError(
                "MCP transport error."
            ) from exc

    async def list_tools(self, *, access_token: str) -> list[Tool]:
        """Discover tools exposed by the MCP server (source of truth)."""
        try:
            async with self.session(access_token) as session:
                result: ListToolsResult = await session.list_tools()
        except (McpClientError,):
            raise
        except MCPError as exc:
            raise McpToolError("MCP protocol error while listing tools.") from exc
        return list(result.tools)

    async def call_tool(
        self,
        *,
        access_token: str,
        name: str,
        arguments: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Invoke an MCP tool and return a structured, safe result dict.

        Returns ``{"is_error": bool, "content": [...], "structured": {...}|None}``.
        Tool-level errors (``is_error=True``) are returned, not raised, so the
        caller can inspect the tool's own error payload.
        """
        request_id = uuid.uuid4().hex[:8]  # for safe log correlation only
        try:
            async with self.session(access_token) as session:
                result: CallToolResult = await session.call_tool(
                    name, arguments or {}
                )
        except McpClientError:
            raise
        except MCPError as exc:
            raise McpToolError(
                f"MCP protocol error calling tool '{name}'."
            ) from exc

        if not isinstance(result, CallToolResult):
            raise McpToolError(
                f"MCP server returned an unexpected result type for '{name}'."
            )
        return _serialize_result(result, request_id=request_id)


def _serialize_result(result: CallToolResult, *, request_id: str) -> dict[str, Any]:
    """Convert a CallToolResult into a plain JSON-safe dict."""
    content = []
    for item in result.content or []:
        dumped = item.model_dump(mode="json", exclude_none=True)
        # Never propagate internal detail beyond what the tool returned.
        content.append(dumped)
    return {
        "is_error": bool(result.is_error),
        "content": content,
        "structured": result.structured_content,
        "request_id": request_id,
    }


__all__ = [
    "BankingMcpClient",
    "McpAuthError",
    "McpClientError",
    "McpToolError",
    "McpUnavailableError",
]
