# Phase 6.1 — Workflow Design

Status: **DESIGN ONLY**. Defines end-to-end workflows, the MCP tool contract per agent, and the transfer-confirmation boundary.

## 1. Agent → MCP tool contract

Tools are invoked through `BankingMcpClient` with the request-scoped access token. Argument dicts are built by **deterministic node code** — the LLM supplies intent/entities, code maps them to validated tool args. Identity args are structurally absent.

### Account Intelligence (read-only allowlist)

| Workflow | MCP tools (in order) |
|---|---|
| List accounts | `get_accounts` |
| Account detail/balance | `get_account_details` / `get_account_balance` |
| Transaction history | `get_transactions` (filters: account_id, dates, type, status, page) |
| Single transaction | `get_transaction_details` |
| Spending analysis | fetch via above → LLM narrative node (no extra tools) |

### Banking Operations (mutation allowlist)

| Workflow | MCP tool | Post-condition |
|---|---|---|
| Prepare transfer | `prepare_transfer` | `PENDING_CLIENT_CONFIRMATION`; **no funds move** |
| Cancel transfer | `cancel_transfer` | state-machine enforced; `CANCELLED` |
| Add beneficiary | `create_beneficiary` | persisted + audited |
| Remove beneficiary | `delete_beneficiary` | fails if referenced by transfers |
| Card block/unblock request | `request_card_action` | `PENDING_ADMIN_APPROVAL`; card status unchanged |
| File dispute | `create_dispute` | `PENDING_ADMIN_APPROVAL`; COMPLETED tx only; no refund |

**Explicitly absent (by design, verified in MCP server):** `confirm_transfer`, `execute_transfer`, any approve/reject tool. Agents must never attempt them.

## 2. Coordinator workflow — canonical sequence

```
1. INTAKE      bind AgentAuthContext; reject non-BANKING_CLIENT / missing customer
2. CLASSIFY    LLM → AgentIntent + confidence + extracted entities
               (entities stored as strings; validated before use)
3. ROUTE       confidence < τ or multi-intent → AWAITING_CLARIFICATION
               single clear intent → specialist subgraph
4. SPECIALIST  executes allowlisted MCP calls; collects ToolResults
5. GATE        if workflow needs confirmation → AWAITING_CONFIRMATION + interrupt()
6. SYNTHESIZE  LLM composes customer-facing reply from ToolResults + status
7. COMPLETE    workflow_status=COMPLETED; final_response set
```

### Clarification loop

`AWAITING_CLARIFICATION` stores `pending_clarification_question`. On resume, the answer is appended to `messages` and the graph re-enters CLASSIFY with the enriched context. Max clarification rounds bounded (recommend 2) → then polite refusal/completion.

## 3. Transfer confirmation — THE critical boundary

### Current reality (verified)

- MCP exposes `prepare_transfer` and `cancel_transfer` — **no confirm tool**.
- Confirmation exists ONLY as REST: `POST /api/v1/transfers/{transfer_id}/confirm` with `TransferConfirmRequest { confirmation_version, source_account_id, beneficiary_id, amount, currency }`.
- `confirm_and_execute_transfer` enforces: ownership (`FOR UPDATE`), exact confirm-binding, idempotent EXECUTED replay, state transition `→ CONFIRMED`, expiry window, beneficiary revalidation, atomic balance movement + audit.

### Designed flow (Phase 6.2+)

```
Customer: "Send 200 TND to Payee X"
  │
  ├─ coordinator → banking_operations
  ├─ prepare_transfer(source, beneficiary, 200, TND)
  │     → PENDING_CLIENT_CONFIRMATION, confirmation_version=1
  ├─ node renders confirmation prompt:
  │     "Transfer 200.00 TND from account … to Payee X (…)? Confirm?"
  ├─ state.pending_transfer_snapshot = {transfer_id, confirmation_version,
  │     source_account_id, beneficiary_id, amount, currency}
  ├─ workflow_status = AWAITING_CONFIRMATION → interrupt()
  │
  │   ═══ WAIT: customer must explicitly confirm ═══
  │
  ├─ resume(answer):
  │     ├─ "yes"/"confirm" → proceed to CONFIRM step
  │     ├─ "no"/"cancel"   → call cancel_transfer → COMPLETED(cancelled)
  │     └─ ambiguous        → re-clarify (bounded)
  │
  ├─ CONFIRM step — INTEGRATION BOUNDARY (see below)
  └─ result → coordinator synthesizes receipt
```

### Integration boundary options (decision required in 6.2)

| Option | Description | Trade-offs |
|---|---|---|
| **A. Agent endpoint calls REST confirm** | After interrupt-resume, backend agent code calls `TransferService.confirm_and_execute_transfer` **directly in-process** (same service the REST router uses) | Cleanest: reuses service, audit, state machine; no HTTP hop; requires agent endpoint to live in backend (it does) |
| B. Agent calls REST endpoint via HTTP | `httpx` POST to own `/transfers/{id}/confirm` | Works but adds self-HTTP hop, needs forwarding the user JWT; more failure modes |
| C. Add `confirm_transfer` MCP tool | Expose confirmation as MCP tool | **Rejected** — violates the deliberate design that agents cannot execute transfers; confirmation must be an explicit human act outside tool-call semantics |

**Recommendation: Option A.** The confirmation step is *not* an agent tool call — it is a deterministic backend operation invoked by the agent runtime after verified customer confirmation, passing `actor_user_id` + echoed `TransferConfirmRequest` built from `pending_transfer_snapshot`. This preserves "no agent can execute a transfer" while enabling the workflow. The LLM never constructs the confirm payload — deterministic code rebuilds it from stored snapshot + customer answer.

### Why the snapshot must be exact

`verify_confirmation_binding` requires the confirm request to echo the *prepared* values. The snapshot captured at prepare-time is the source; the customer's "yes" only triggers submission — it does not let the LLM alter amount/account/beneficiary.

## 4. Other sensitive workflows

### Card action

`request_card_action(BLOCK|UNBLOCK, reason)` → `PENDING_ADMIN_APPROVAL`. Response must tell customer: "request submitted, awaiting administrator approval; card status unchanged until then." No polling loop in v1 — optional later "check status" via `get_cards`/`get_card_details` (CardRequest status visible via card detail? — verify field exposure in 6.2; if not exposed, read-only status check may need `get_card_details` extension — flag as open item).

### Dispute

`create_dispute(tx_id, reason, description)` → `PENDING_ADMIN_APPROVAL`, no refund. Eligibility errors (non-COMPLETED tx, duplicate active dispute) surface as `ToolError` → coordinator relays safe message.

### Beneficiary delete

Guarded by transfer references — `ToolError` explains why; coordinator suggests canceling transfers first (it cannot — cancel is a separate explicit workflow).

## 5. Error & safety flows

| Scenario | Behavior |
|---|---|
| MCP tool `is_error` | ToolResult.is_error → coordinator relays `summary` (safe message) |
| `McpUnavailableError` | workflow FAILED; coordinator: "banking service temporarily unavailable" |
| `McpAuthError` | abort; surface re-login guidance; never retry with stale token |
| LLM proposes identity args | deterministic arg-builder strips/rejects — cannot happen by construction |
| LLM hallucinates tool name | allowlist check before `call_tool` → ToolError-safe fallback |
| Interrupt resume mismatch | validate `interrupt_id`/kind; else restart intake |
| Duplicate submission | rely on backend idempotency (`idempotency_key` on prepare; service-level guards elsewhere) |

## 6. Audit & observability

- Every MCP tool call already writes `AuditLog` rows via backend services (actor = `ctx.user_id`) — agents inherit this for free.
- Agent layer adds its own audit needs: intent classification, clarification rounds, confirmation answers. Recommend a lightweight `agent_events` record (decision: reuse `audit_log` with `entity_type="agent_workflow"` vs new table — Phase 6.2 decision; audit_log is append-only and fits).
- Never log tokens or full tool payloads; log tool name + entity ids + outcome.

## 7. Test strategy (Phase 6.2)

| Layer | Tests |
|---|---|
| Unit | state transitions, arg-builder validation, allowlist enforcement, sanitize_state denylist, intent parsing |
| Graph | routing correctness per intent, clarify loop bounds, interrupt/resume round-trip (MemorySaver), FAILED paths |
| MCP integration | each specialist subgraph against real MCP server + PG (reuse MCP test fixtures) |
| Security | token never in checkpoint (serialize state → assert absent), no identity args reachable, non-client role rejected, confirm cannot be triggered without explicit resume answer |
| E2E | prepare→interrupt→resume(yes)→executed; prepare→resume(no)→cancelled; expired window → EXPIRED |

## 8. Open items carried to Phase 6.2

1. Confirm-integration option A vs B — recommend A (in-process service call).
2. Whether card-request status is visible to customers via existing `get_card_details` — verify schema; may need read-only field (no business-logic change).
3. Agent endpoint shape (REST `/api/v1/agent/chat`? SSE streaming?) — Phase 6.2 scope.
4. Groq model + `langchain-groq` vs raw `groq` SDK — dependency decision.
5. Checkpointer: `langgraph-checkpoint-postgres` vs dev `MemorySaver`.
