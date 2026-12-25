# Phase 6.2 — LangGraph Foundation & State Management

Technical foundation for the agentic layer. Implements state schema, runtime
authentication context, a minimal executable StateGraph, and checkpoint
plumbing — **no agents, routing, LLM, or MCP calls yet**.

## 1. Dependencies installed

| Package | Version | Role |
|---|---|---|
| `langgraph` | 1.3.4 | StateGraph, state channels, checkpoint protocol |
| `langgraph-checkpoint` | 4.4.2 | Checkpoint saver protocol (`BaseCheckpointSaver`) |
| `langgraph-checkpoint-postgres` | 3.3.0 | `AsyncPostgresSaver` for durable checkpoints |
| `langchain-core` | 1.9.6 | `langgraph` transitive dep (`BaseMessage`, reducers) |
| `langgraph-sdk` / `langsmith` / `ormsgpack` / `psycopg-pool` | transitives | checkpoint serialization, PG connection pool |

Pinned in both `backend/requirements.txt` and `backend/pyproject.toml`.
`langgraph-checkpoint-postgres` is installed now but only exercised by the
async factory — no test requires a live database.

## 2. Implemented architecture

```
backend/app/agents/
├── __init__.py          # package marker (already existed)
├── auth.py              # AgentAuthContext + ContextVar runtime binding
├── checkpoints.py       # checkpointer factory (memory | postgres)
├── graph.py             # build_graph(): intake → completion StateGraph
└── state.py             # BankingState TypedDict + enums + sanitizer
```

Existing placeholders (`coordinator/`, `account_intelligence/`,
`banking_operations/`, `nodes.py`, `routing.py`) remain untouched — Phase 6.3+
fills them.

### Graph lifecycle (implemented)

- `build_graph(checkpointer=None, backend=None)` compiles a `StateGraph`.
- Nodes: `intake` (validates auth context — fails closed), `completion`
  (writes `final_response`, marks `COMPLETED`).
- Edge: `START → intake → completion → END`. No conditional routing, no LLM,
  no MCP.
- `checkpointer` may be injected; otherwise `get_checkpointer()` is used
  (`memory` by default; `postgres` requires the async factory).

## 3. State structure (`state.py`)

`BankingState` is a `TypedDict` with LangGraph reducers (`add_messages` on
messages). Fields, grouped per the 6.1 design:

| Group | Fields |
|---|---|
| Conversation | `messages`, `user_request`, `final_response` |
| Intent/orchestration | `detected_intent` (`AgentIntent`), `selected_agent` (`AgentType`), `workflow_status` (`WorkflowStatus`), `workflow_step`, `clarification_requested`, `needs_clarification` |
| Tool results | `tool_results` (list of `ToolResult` dicts: name, ok, summary, refs) |
| Sensitive workflow | `pending_confirmation` (reference only), `pending_transfer_snapshot`, `prepared_transfer_id`, `operation_result` |
| Errors | `error` (`AgentError` dict: code, message, retryable) |

**Not in State, by construction:** `access_token`, `refresh_token`,
`password`, `Authorization` headers, DB sessions, `AgentAuthContext`
object itself. `assert_state_safe()` recursively scans a state dict and
raises `ValueError` if any forbidden key appears — used by tests today and
available as a checkpoint-write guard for future nodes.

## 4. Runtime authentication context (`auth.py`)

- `AgentAuthContext` dataclass: `user_id`, `role`, `access_token`,
  `customer_id`, `pdi`. `repr()` omits the token.
- `ContextVar`-backed: `set_agent_auth_context()` returns a token,
  `get_agent_auth_context()` fails closed (`UnauthorizedError`) when unset,
  `require_customer_agent_context()` additionally enforces
  `BANKING_CLIENT` role + `customer_id` (`ForbiddenError` for admins).
- Always reset via the returned token (try/finally). ContextVars give
  per-async-task isolation — concurrent invocations cannot see each other's
  context.
- The token is supplied explicitly per graph invocation by the (future) API
  layer; it is never read from env/config and never passed through `BankingState`.

## 5. Graph execution example (verified)

```python
async with open_agent_checkpointer() as checkpointer:   # or get_checkpointer()
    graph = build_graph(checkpointer=checkpointer)
    ctx = AgentAuthContext(user_id=..., role="BANKING_CLIENT",
                           access_token=<request JWT>, customer_id=...)
    cv = set_agent_auth_context(ctx)
    try:
        out = await graph.ainvoke(
            {"user_request": "show my balance"},
            config={"configurable": {"thread_id": str(conversation_id)}},
        )
    finally:
        reset_agent_auth_context(cv)
    # out["workflow_status"] == WorkflowStatus.COMPLETED
    # out["final_response"] == "Request received."
```

## 6. Checkpointing strategy

| Backend | Status | Notes |
|---|---|---|
| `memory` (`AGENT_CHECKPOINT_BACKEND=memory`, **default**) | implemented + tested | `MemorySaver`; dev/tests only — lost on restart, single-process |
| `postgres` (`AGENT_CHECKPOINT_BACKEND=postgres`) | implemented, **not PG-tested here** | `AsyncPostgresSaver.from_conn_string(DATABASE_URL)` + `await saver.setup()` |

PostgreSQL checkpoint tables (`checkpoints`, `checkpoint_blobs`,
`checkpoint_writes`, `checkpoint_migrations`) are created by
`saver.setup()` in LangGraph's own namespace — **not** Alembic-managed and
**not** banking tables. They store orchestration state only; business truth
remains in the banking schema. Thread isolation via `thread_id`.

Deferred: running the Postgres path against `TEST_DATABASE_URL` (user's PG
environment), checkpoint TTL/cleanup policy, and deciding whether agent
conversations need an Alembic-tracked table for listing/ownership.

## 7. Security controls implemented & tested

- **Fail closed:** no auth context → `UnauthorizedError` at `intake`.
- **Role gate:** non-customer context → `ForbiddenError`.
- **No credential persistence:** token lives only in a `ContextVar` for the
  duration of the call; test asserts the distinctive token string never
  appears in serialized checkpoint values.
- **Sanitizer:** `assert_state_safe()` rejects credential-like keys at any
  depth (parametrized test over `access_token`/`refresh_token`/`password`/
  `jwt`/`authorization`).
- **Log hygiene:** `AgentAuthContext.__repr__` excludes the token; no module
  logs state or context objects.
- **Isolation:** thread-per-conversation checkpoint isolation and
  concurrent-invocation context isolation both tested.

## 8. Tests

`tests/unit/test_phase6_2_langgraph.py` — **20 tests**: state enums/tool
result, sanitizer accept/reject, graph compile+execute, missing-auth
fail-closed, non-customer rejection, status transition, token absence from
checkpoint, thread isolation, concurrent isolation, context reset,
repr hygiene, context round-trip, checkpointer factory (memory OK, sync PG
refused with guidance, unknown backend rejected).

## 9. Results

- New suite: **20 passed**.
- Backend unit regression: **95 passed** (75 prior + 20 new).
- Backend integration: unchanged (33 collected; PG-gated tests skip locally).
- MCP suite: untouched.

## 10. Known limitations & Phase 6.3 next steps

- No agent nodes/routing/LLM/MCP yet — graph is a skeleton by design.
- Postgres checkpointer untested against a live DB; memory default is for
  dev only — **do not ship memory checkpointer to multi-instance deploys**.
- No interrupt/resume wired yet (transfer confirmation design is ready in
  `phase6.1_workflow_design.md`).
- No agent HTTP endpoint; `BankingMcpClient` is not yet invoked by the graph.
- Checkpoint table lifecycle (cleanup, retention) undecided.
