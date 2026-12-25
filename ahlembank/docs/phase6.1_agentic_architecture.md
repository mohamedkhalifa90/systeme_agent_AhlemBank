# Phase 6.1 — Agentic Architecture & LangGraph Design

Status: **DESIGN ONLY** — no LangGraph code implemented. This document guides Phase 6.2.

## 1. Scope and existing capabilities

### Implemented (verified, not proposed)

| Capability | Location | Notes |
|---|---|---|
| JWT auth (HS256, access+refresh, rotation, reuse detection) | `backend/app/identity/` | `/api/v1/auth/login|refresh|logout` |
| Authenticated user context | `backend/app/api/dependencies.py` | `get_current_user` → `CurrentUserContext(user_id, role, pdi, customer_id)` |
| Banking business services | `backend/app/banking/*/service.py` | ownership checks, state machines, `SELECT FOR UPDATE`, audit |
| Banking MCP Server | `mcp-server/banking_mcp/` | 20 tools, JWT middleware, ContextVar identity |
| MCP Client | `backend/app/mcp/client.py` | `BankingMcpClient` — Streamable HTTP, per-call session, Bearer token per call |
| Agent package placeholders | `backend/app/agents/{coordinator,account_intelligence,banking_operations}/`, `graph.py`, `nodes.py`, `routing.py`, `state.py` | empty `__init__.py` stubs only |

### Not implemented (must not be assumed)

- LangGraph, LangChain, Groq SDK — **no dependencies installed**.
- Redis — not installed; PostgreSQL is the only persistence.
- Any agent workflow persistence table — **no migration exists**.
- `confirm_transfer` / `execute_transfer` MCP tool — **intentionally absent**; confirmation exists only as REST `POST /api/v1/transfers/{id}/confirm` requiring `TransferConfirmRequest`.
- Admin approval tools on MCP — decisions remain REST-only (`BANKING_ADMIN`).

## 2. Agent topology — exactly three agents

```
Customer request (authenticated REST/agent endpoint — Phase 6.2+)
        │
        ▼
┌─────────────────────────────────────────────┐
│         COORDINATOR AGENT (LangGraph)        │
│  intent classification · routing · orchestration │
│  clarification · result composition · final reply │
└──────┬──────────────────┬───────────────────┘
       │ routes to        │ routes to
       ▼                  ▼
┌──────────────────┐  ┌──────────────────────────┐
│ ACCOUNT          │  │ BANKING OPERATIONS AGENT  │
│ INTELLIGENCE     │  │                          │
│ AGENT            │  │ prepare/cancel transfer  │
│                  │  │ beneficiary CUD          │
│ accounts         │  │ card action requests     │
│ balances         │  │ dispute creation         │
│ transactions     │  │                          │
│ spending insight │  │ (NO confirm/execute,      │
│                  │  │  NO approvals)            │
└──────────────────┘  └──────────────────────────┘
       │                        │
       └──────────┬─────────────┘
                  ▼
        BankingMcpClient (per-call JWT session)
                  ▼
        MCP Server → backend services → PostgreSQL
```

Rules enforced by construction:
- Agents never touch PostgreSQL, never call backend services directly — only `BankingMcpClient`.
- Agents cannot call each other; the Coordinator is the only router.
- Identity (`customer_id`, `user_id`, `role`) is injected from the authenticated request context into the MCP call path — never an LLM-controlled argument (already enforced server-side; agents must not attempt to pass it).
- No agent can approve operations; `BANKING_ADMIN` decisions stay on REST.

## 3. Main graph (LangGraph)

```
START
  │
  ▼
coordinator_intake ──► coordinator_classify ──► route_decision
        │                   (LLM: intent)          │
        │                                    ┌─────┼──────────┐
        │                              account_intel   banking_ops   clarify/final
        │                                    │            │
        ▼                                    ▼            ▼
   (clarify loop)                      subgraph A     subgraph B
        │                                    │            │
        └──────────────► coordinator_synthesize ◄──────────┘
                                   │
                                   ▼
                                END
```

### Nodes (proposed, Phase 6.2)

| Node | Type | Responsibility |
|---|---|---|
| `coordinator_intake` | deterministic | Validate request envelope, bind `AuthContext`, initialize workflow record |
| `coordinator_classify` | LLM-assisted | Map request → intent enum + confidence; ambiguous → `clarify` |
| `route_decision` | deterministic | Conditional edge on intent → specialist or clarify/end |
| `account_intelligence` | subgraph | Read-only MCP tool orchestration (see §4) |
| `banking_operations` | subgraph | Mutation MCP tool orchestration + confirmation gate (§6 of workflow doc) |
| `coordinator_synthesize` | LLM-assisted | Compose final customer-facing answer from tool results + state |
| `clarify` | deterministic+LLM | Ask one focused question; resume on answer |

### Conditional edges

- `route_decision`: `intent ∈ {ACCOUNT_QUERY}` → account_intelligence; `intent ∈ {TRANSFER, BENEFICIARY, CARD_ACTION, DISPUTE}` → banking_operations; `confidence < threshold` or multi-intent → clarify; `intent = GENERAL` → synthesize directly.
- After specialist returns: `workflow_status == AWAITING_CONFIRMATION` → interrupt (see workflow doc); `== COMPLETED` → synthesize; `== FAILED` → error path → synthesize safe message.

### Interrupt & resume

LangGraph `interrupt()` is used **only** for customer-facing pauses:
1. Transfer confirmation (awaiting explicit yes/details).
2. Ambiguity clarification.

Resume contract: the checkpoint stores `interrupt_id` + payload; the client resumes by sending the customer's answer. **Interrupt payloads must never contain the access token** (see §5).

## 4. Specialist subgraphs

### Account Intelligence (read-only)

Nodes: `fetch_accounts` → `fetch_detail` → `analyze` (LLM for spending summaries) → return.
MCP tools allowed: `get_accounts`, `get_account_details`, `get_account_balance`, `get_transactions`, `get_transaction_details`. No mutations — enforced by an allowlist in the subgraph, not by trusting the LLM.

### Banking Operations (mutations)

Nodes: `validate_intent` (deterministic arg extraction + schema check) → `execute_tool` (one MCP call) → `post_action` (synthesize receipt/next step).
MCP tools allowed: `prepare_transfer`, `cancel_transfer`, `create_beneficiary`, `delete_beneficiary`, `request_card_action`, `create_dispute`. **`confirm_transfer` does not exist on MCP** — see workflow doc §transfer-confirmation for the handoff.

## 5. MCP integration & token security

`BankingMcpClient` usage contract for agents:

- **Token source**: the access token arrives with the authenticated request (JWT validated by existing `get_current_user`); it is placed into the LangGraph **input context**, not into checkpointed state.
- **Per-call propagation**: agent nodes call `await client.call_tool(access_token=ctx.token, name=..., arguments=...)`. The client already guarantees per-call session + header-only transport.
- **Checkpoint exclusion**: the token must be stored in a field marked non-persisted (e.g., `AuthContext` held in a `contextvars`-style runtime object or explicitly excluded from the checkpointer serializer). Proposed mechanism: keep tokens in `RunnableConfig["configurable"]`/runtime context passed per-invocation rather than in `BankingState` — LangGraph checkpoints serialize `state`, so anything in state must be token-free by construction.
- **Refresh tokens**: never enter the agent layer. Expired access token → safe error → client re-authenticates via REST `/auth/refresh` outside the graph.
- **No identity args**: tool argument dicts are built by deterministic node code from validated intent + state; `customer_id`/`user_id`/`role` keys are structurally impossible (server schemas reject them anyway).

## 6. LLM integration (Groq) — responsibilities split

| LLM (Groq) may do | Deterministic code must do |
|---|---|
| Intent classification, entity extraction (amounts, dates, names as *strings*) | All authorization, ownership, state-machine, idempotency, audit |
| Clarifying-question phrasing | Tool allowlists per agent |
| Final answer composition from tool results | Argument schema validation before MCP calls |
| Spending-analysis narrative over fetched data | Confirm-binding verification (backend service) |
| | Transfer confirmation gate, admin-approval awareness |

The LLM never sees raw DB rows — only MCP tool JSON results. It never decides *whether* an operation is permitted; backend services remain the sole authority.

Provider integration point (Phase 6.2+): `langchain-groq` `ChatGroq` behind a thin `app/agents/llm.py` factory reading `GROQ_API_KEY`/`GROQ_MODEL` settings — **dependency not yet added**.

## 7. Persistence & checkpointer decision

- **PostgreSQL = source of truth** for all banking state (unchanged).
- LangGraph checkpoints (conversation/workflow resume state) need a checkpointer. Options:
  - `langgraph-checkpoint-postgres` (recommended): durable, consistent with PG source-of-truth, supports interrupts across restarts.
  - In-memory `MemorySaver`: dev-only, loses state on restart — acceptable for early 6.2 bring-up but not production semantics.
- **Sensitive business state** (prepared transfer details awaiting confirmation, pending card/dispute requests) already lives in PostgreSQL tables — checkpoints store only *references* (IDs) and conversation context, never duplicating business truth.
- **Missing capability flagged**: there is no `agent_conversations`/`agent_workflows` table today. Phase 6.2 must either (a) rely solely on the LangGraph PG checkpointer for conversation state, or (b) add a lightweight workflow-record table via Alembic migration. Decision deferred — recommend (a) first, revisit if audit requirements demand first-class workflow records.

## 8. Error handling strategy

| Failure | Handling |
|---|---|
| MCP server unavailable/timeout | `McpUnavailableError` → node returns `workflow_status=FAILED` with safe message; coordinator synthesizes apology + retry hint |
| Token expired/invalid | `McpAuthError` → escalate to client re-auth; never retry silently inside graph |
| Tool error (`is_error`) | Surface tool's safe message to user via coordinator; no internal details |
| LLM failure/timeout | Fallback: deterministic template response for read queries; for mutations, abort before any MCP call |
| Interrupt payload lost | Checkpoint resume validates `interrupt_id`; mismatch → restart workflow safely |

All agent-facing errors reuse the existing `AppException` taxonomy where possible; MCP client errors map to workflow `FAILED` states, not crashes.

## 9. Identified conflicts / gaps (honest list)

1. **No `confirm_transfer` on MCP** — by design. The transfer-confirmation workflow must call the REST confirm endpoint (or a future backend-internal service call) *outside* the MCP tool surface. This is the main architectural boundary to resolve in 6.2 (see workflow doc).
2. **No checkpointer dependency** — `langgraph-checkpoint-postgres` (or equivalent) must be added; not installed today.
3. **No agent endpoint** — there is no `/api/v1/agent/*` route yet; Phase 6.2 defines how requests enter the graph (likely a new authenticated endpoint returning SSE/JSON).
4. **No conversation persistence table** — see §7.
5. **Token-in-checkpoint risk** — must be designed out explicitly (§5); LangGraph serializes state, so tokens belong in runtime config, not `BankingState`.
6. **LLM cost/latency** — classify-then-route adds an LLM hop to every request; deterministic fast-path for obvious read intents is recommended.

## 10. Proposed directory structure (Phase 6.2+)

```
backend/app/agents/
  __init__.py
  state.py              # BankingState, AgentIntent, WorkflowStatus enums
  graph.py              # build_graph() → compiled LangGraph
  nodes.py              # coordinator nodes (intake, classify, route, synthesize, clarify)
  routing.py            # conditional edge functions
  llm.py                # Groq client factory (thin wrapper)
  mcp_tools.py          # per-agent tool allowlists + argument builders
  coordinator/
    __init__.py
  account_intelligence/
    __init__.py
    subgraph.py         # read-only subgraph definition
  banking_operations/
    __init__.py
    subgraph.py         # mutation subgraph + confirmation gate
  workflows/
    transfer_confirmation.py   # interrupt/resume logic (see workflow doc)
```

Minimal and consistent with existing `app/banking/<domain>/{models,repository,service,schemas,router}.py` layout; placeholders already occupy these paths.
