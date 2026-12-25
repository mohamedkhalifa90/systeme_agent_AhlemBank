"""LangGraph-compatible adapter over BankingMcpClient (Phase 6.3).

Bridges deterministic agent code and the MCP transport:

    agent node → AgentMcpToolAdapter.invoke(name, args)
               → tool catalog allowlist (mcp_tools.py)
               → AgentAuthContext from ContextVar (request-scoped JWT)
               → BankingMcpClient.call_tool(access_token=..., ...)
               → normalized ToolResult

Security properties:
- The access token is read from the request-scoped ContextVar at call time
  and passed explicitly to the client — never stored on the adapter,
  never placed in arguments, never written to state.
- Identity fields are NOT model-controllable: any identity-shaped argument
  (customer_id, user_id, role, ...) is rejected before any network call.
  Identity on the MCP server derives exclusively from the JWT.
- Missing/invalid auth context fails closed via
  require_customer_agent_context() before the client is touched.
- McpClientError subclasses (McpAuthError / McpUnavailableError /
  McpToolError) propagate unchanged — the existing error hierarchy is the
  contract; no wrapping that could leak internals.
- Tool-level failures (is_error=True) are returned as ToolResult, not
  raised, so agents can react without exception-driven control flow.
"""

from __future__ import annotations

import logging
from typing import Any

from app.agents.auth import require_customer_agent_context
from app.agents.mcp_tools import get_tool_spec
from app.agents.state import ToolResult
from app.core.exceptions import ValidationError
from app.mcp.client import BankingMcpClient

logger = logging.getLogger(__name__)

# Argument keys that would let a caller (or the LLM) smuggle identity into a
# tool call. MCP tools derive identity from the JWT only — these are always
# rejected, even though no current tool accepts them.
IDENTITY_ARGUMENT_DENYLIST: frozenset[str] = frozenset(
    {
        "customer_id",
        "user_id",
        "actor_user_id",
        "reviewer_id",
        "role",
        "pdi",
        "customer",
        "account_customer_id",
    }
)

_MAX_SUMMARY_LEN = 200


class AgentMcpToolAdapter:
    """Invoke allowlisted MCP tools on behalf of the current request.

    Stateless with respect to credentials: the client holds no token and the
    adapter holds no per-request data — everything flows through arguments
    and the ContextVar.
    """

    def __init__(self, client: BankingMcpClient) -> None:
        self._client = client

    @classmethod
    def from_settings(cls) -> "AgentMcpToolAdapter":
        return cls(BankingMcpClient.from_settings())

    async def invoke(
        self,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Call one catalogued MCP tool and return a normalized ToolResult.

        Raises (before any network I/O):
        - ForbiddenError / NotFoundError — tool not in the agent allowlist.
        - ValidationError — malformed arguments or identity-shaped keys.
        - UnauthorizedError / ForbiddenError — missing/invalid auth context.
        McpClientError subclasses propagate from the transport layer.
        """
        spec = get_tool_spec(tool_name)  # allowlist gate — fails closed
        args = self._validate_arguments(arguments)
        ctx = require_customer_agent_context()  # request-scoped JWT or fail

        # Token is used once, for this call only; never stored or logged.
        raw = await self._client.call_tool(
            access_token=ctx.access_token,
            name=spec.name,
            arguments=args,
        )
        return self._normalize(spec.name, raw)

    # -- internals -----------------------------------------------------

    @staticmethod
    def _validate_arguments(
        arguments: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if arguments is None:
            return {}
        if not isinstance(arguments, dict):
            raise ValidationError("Tool arguments must be a JSON object.")
        offenders = sorted(
            key for key in arguments if str(key).lower() in IDENTITY_ARGUMENT_DENYLIST
        )
        if offenders:
            raise ValidationError(
                "Identity fields are not allowed as tool arguments: "
                + ", ".join(offenders)
            )
        return dict(arguments)

    @staticmethod
    def _normalize(tool_name: str, raw: dict[str, Any]) -> ToolResult:
        is_error = bool(raw.get("is_error"))
        summary = AgentMcpToolAdapter._extract_summary(raw, is_error=is_error)
        return ToolResult(
            tool_name=tool_name,
            is_error=is_error,
            summary=summary[:_MAX_SUMMARY_LEN],
            data_ref=None,
            raw=raw,
        )

    @staticmethod
    def _extract_summary(raw: dict[str, Any], *, is_error: bool) -> str:
        """Deterministic, credential-free summary from the tool payload."""
        content = raw.get("content") or []
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text":
                text = str(item.get("text", "")).strip()
                if text:
                    return ("Error: " if is_error else "") + text
        structured = raw.get("structured")
        if isinstance(structured, dict):
            for key in ("message", "error", "detail"):
                value = structured.get(key)
                if isinstance(value, str) and value.strip():
                    return ("Error: " if is_error else "") + value.strip()
        return "Tool call failed." if is_error else "Tool call succeeded."


__all__ = [
    "AgentMcpToolAdapter",
    "IDENTITY_ARGUMENT_DENYLIST",
]
