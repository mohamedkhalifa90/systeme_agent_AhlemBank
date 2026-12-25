# Phase 6.3 — MCP Client Integration with LangGraph

Infrastructure integration only: connects the Phase 5.5 `BankingMcpClient`
to the Phase 6.2 LangGraph foundation via a deterministic tool catalog and a
request-scoped adapter. **No agents, routing, LLM, or workflows yet.**

## 1. Components

| Module | Responsibility |
|---|---|
| `app/mcp/client.py` (existing, unchanged) | Streamable-HTTP transport, per-call sessions, Bearer auth, typed errors |
| `app/agents/mcp_tools.py` (new) | Deterministic allowlist catalog: 19 tools in 2 categories |
| `app/agents/mcp_adapter.py` (new) | `AgentMcpToolAdapter` — catalog gate → auth context → client → `ToolResult` |
| `app/agents/auth.py` (existing) | `AgentAuthContext` + ContextVar, fail-closed accessors |
| `app/agents/state.py` (existing) | `ToolResult` normalized output shape |

Call chain:

```
agent node
  → adapter.invoke(tool_name, arguments)
      1. get_tool_spec(name)          # allowlist; Forbidden/NotFound
      2. _validate_arguments(args)    # dict-only, identity denylist
      3. require_customer_agent_context()  # ContextVar → JWT or fail closed
      4. client.call_tool(access_token=ctx.access_token, ...)
      5. _normalize → ToolResult
```

## 2. Tool catalog (`mcp_tools.py`)

Exactly the 19 tools implemented by the MCP server — verified against
`mcp-server/banking_mcp/tools/*.py`:

- **ACCOUNT_INTELLIGENCE (13, read-only):** `get_accounts`,
  `get_account_details`, `get_account_balance`, `get_transactions`,
  `get_transaction_details`, `get_beneficiaries`, `get_beneficiary_details`,
  `get_transfers`, `get_transfer_details`, `get_cards`, `get_card_details`,
  `get_disputes`, `get_dispute_details`
- **BANKING_OPERATIONS (6, writes):** `create_beneficiary`,
  `delete_beneficiary`, `prepare_transfer`, `cancel_transfer`,
  `request_card_action`, `create_dispute`

Explicitly forbidden (in `FORBIDDEN_TOOL_NAMES`, rejected with
`ForbiddenError` even if a future server exposes them): `confirm_transfer`,
`execute_transfer`, `approve_*`/`reject_*` variants, `mcp_ping`. Unknown
names → `NotFoundError`. The allowlist — not the server's tool list — is the
authority for what agents may call.

## 3. Authentication flow

- `AgentAuthContext` is bound per request via ContextVar (Phase 6.2).
- `invoke()` calls `require_customer_agent_context()` **at execution time**:
  missing context → `UnauthorizedError`; non-customer role → `ForbiddenError`.
- The JWT is read from `ctx.access_token` and passed as the explicit
  `access_token=` argument to `BankingMcpClient.call_tool` — which puts it on
  a per-call `httpx2.AsyncClient` and closes it with the session.
- The adapter stores **no** token, holds **no** per-request state, and its
  `repr`/`vars` contain no credentials.

## 4. Tool invocation lifecycle

1. **Gate:** `get_tool_spec()` — unknown → `NotFoundError`, forbidden →
   `ForbiddenError`. Nothing reaches the network.
2. **Validate:** arguments must be a `dict`; identity-shaped keys
   (`customer_id`, `user_id`, `actor_user_id`, `reviewer_id`, `role`, `pdi`,
   `customer`, `account_customer_id`) → `ValidationError`. Identity on the
   MCP server derives exclusively from the JWT — it is never an argument.
3. **Auth:** `require_customer_agent_context()` — fails closed.
4. **Invoke:** `client.call_tool(access_token=..., name=..., arguments=...)`
   — short-lived session, per Phase 5.5.
5. **Normalize:** `ToolResult(tool_name, is_error, summary, raw)`.
   `summary` is a deterministic, truncated extraction from the tool's text
   content — no business logic, no credential material (tokens are never in
   payloads; `assert_state_safe` remains the checkpoint guard).

## 5. Error handling

| Failure | Behavior |
|---|---|
| Unknown/forbidden tool | `NotFoundError` / `ForbiddenError` before I/O |
| Bad arguments / identity keys | `ValidationError` before I/O |
| Missing/invalid auth context | `UnauthorizedError` / `ForbiddenError` before I/O |
| `McpAuthError` (401/403/empty token) | propagates unchanged |
| `McpUnavailableError` (timeout/connect/HTTP) | propagates unchanged |
| `McpToolError` (protocol/not-found/transport) | propagates unchanged |
| Tool-level `is_error=True` | returned as `ToolResult(is_error=True)` — not raised |

The Phase 5.5 error hierarchy is the contract; the adapter adds no wrapping
that could obscure or leak internals.

## 6. Security boundaries

- **Token isolation:** ContextVar per async task + per-call HTTP client —
  concurrent invocations provably carry distinct tokens (tested).
- **No token in state/checkpoints:** tokens never enter `BankingState`;
  `ToolResult.raw` contains only server payloads; `assert_state_safe` still
  guards checkpoint writes.
- **No identity via arguments:** denylist rejects identity keys; even if the
  LLM emitted `customer_id`, the call fails before the network.
- **No business-rule bypass:** adapter contains zero banking logic; all
  ownership/state/approval enforcement stays in backend services behind MCP.
- **No logs of credentials:** adapter logs nothing; `ToolResult` and client
  errors carry safe messages only.

## 7. Tests — `tests/unit/test_phase6_3_mcp_integration.py` (31 tests)

- **Registry (7):** exact 19-tool catalog, category split, forbidden/unknown
  rejection, `mcp_ping` exclusion, deterministic listing.
- **Auth/adapter (10):** success normalization, correct token delivery,
  fail-closed missing context, admin rejection, no token stored, argument
  pass-through, 8 identity-key rejections (parametrized), non-dict args.
- **Errors (6):** `McpAuthError`/`McpUnavailableError`/`McpToolError`
  propagation, tool-level error → `ToolResult`, forbidden/unknown tools never
  reach the client.
- **Concurrency (1):** two simultaneous invocations with different tokens —
  distinct tokens recorded per call, no leakage.
- **State security (2):** `ToolResult` dump is `assert_state_safe`-clean and
  token-free.

All use a fake client — no live server, DB, or credentials required.

## 8. Results

- Backend unit: **126 passed** (95 prior + 31 new).
- Backend full suite: **126 passed, 33 skipped** (PG-gated integration tests
  skip locally without `TEST_DATABASE_URL`).
- MCP server suite: **34 passed, 39 skipped** (unchanged).

## 9. Limitations / deferred

- The adapter is invoked directly by agent nodes; it is not yet a LangGraph
  `BaseTool` — that wrapping arrives with the agent nodes (Phase 6.4+).
- No live-MCP end-to-end test for the adapter path (client-level live tests
  remain env-gated from Phase 5.5).
- `ToolResult.data_ref` is not yet populated — entity-reference extraction
  belongs to the agent layer that knows which field matters per intent.
- Write-tool category is catalogued but no agent may call it until routing
  and confirmation workflows exist.
