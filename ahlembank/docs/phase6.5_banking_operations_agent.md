# Phase 6.5 — Banking Operations Agent

Second specialized agent: customer-initiated write operations —
beneficiary create/delete, transfer prepare/cancel, card action requests,
dispute creation — exclusively through the six `BANKING_OPERATIONS` MCP
tools. Reuses the Phase 6.4 Groq client, Phase 6.3 adapter, Phase 6.2
state/auth. No Coordinator, no confirmation workflow, no admin actions.

## 1. Architecture

```
backend/app/agents/banking_operations/
├── agent.py     # BankingOperationsAgent.run()
├── prompts.py   # PLAN + SYNTH prompts, tool catalog, SAFETY_NOTES
├── tools.py     # TOOL_ARG_SPECS + validate_tool_call (write kinds)
└── nodes.py     # node factory + build_banking_operations_graph()
```

Pipeline mirrors Account Intelligence:

1. `require_customer_agent_context()` — fail closed.
2. LLM `complete_json` plan → `{action: tool_call|clarify|decline}`.
3. `validate_tool_call()` — `BANKING_OPERATIONS` category only, per-tool
   arg specs, coercion, missing-field detection.
4. `AgentMcpToolAdapter.invoke()` — request-scoped JWT → MCP.
5. LLM `complete` synthesis with deterministic `SAFETY_NOTES` injected.

Graph surface: `build_banking_operations_graph(agent, checkpointer)` →
`START → banking_operations → END`.

## 2. Tool permissions

Exactly the six write tools, verified against MCP server signatures:

| Tool | Key args (validated) |
|---|---|
| `create_beneficiary` | name/bank_name (1–150), account_number (1–34), is_internal?, internal_account_id? |
| `delete_beneficiary` | beneficiary_id (uuid) |
| `prepare_transfer` | source_account_id, beneficiary_id (uuid), amount (decimal >0, ≤18 digits, ≤2dp), currency (ISO-3), description (≤500)?, idempotency_key (8–128)? |
| `cancel_transfer` | transfer_id (uuid) |
| `request_card_action` | card_id (uuid), request_type (BLOCK\|UNBLOCK), reason (1–1000) |
| `create_dispute` | transaction_id (uuid), reason (1–200), description (1–2000) |

Read-only tools → `ForbiddenError`; admin/confirm/execute/unknown →
rejected before the adapter. Identity keys remain blocked by the adapter
denylist plus unknown-arg rejection.

## 3. Transfer safety (mandatory guarantees)

- `prepare_transfer` is the ONLY transfer write reachable — there is no
  `confirm_transfer`/`execute_transfer` anywhere in catalog, adapter, or
  prompts; tests prove only `prepare_transfer` is ever invoked.
- On success the agent stores `pending_transfer_id`,
  `affected_entity_id`, and `pending_transfer_snapshot` containing
  **exactly the five `TransferConfirmRequest` echo fields**:
  `confirmation_version`, `source_account_id`, `beneficiary_id`,
  `amount`, `currency` — nothing else (no status, description,
  timestamps, or failure_reason). The reference is recorded **only**
  when the backend reports `PENDING_CLIENT_CONFIRMATION`; any other
  status produces no pending reference.
- **The snapshot is not authoritative.** PostgreSQL remains the sole
  source of truth. The future confirmation workflow must reload the
  persisted transfer and revalidate every field through the existing
  `confirm_and_execute_transfer` service (ownership `FOR UPDATE`,
  confirm-binding, expiry, beneficiary revalidation) — checkpointed
  details are never trusted as fact. This change introduces no
  confirmation or execution capability.
- `SAFETY_NOTES["prepare_transfer"]` is injected verbatim into the
  synthesis prompt: *prepared only, NOT executed, no funds moved, awaits
  customer confirmation.* Backend status `PENDING_CLIENT_CONFIRMATION` is
  passed through as data.
- Failed preparation → `FAILED` state, no `pending_transfer_*` fields,
  tool error summary surfaced (e.g. insufficient balance, invalid state).

## 4. Card & dispute safety

- `request_card_action` → `SAFETY_NOTES` mandates "request pending
  administrator approval; card status has NOT changed"; backend
  `PENDING_ADMIN_APPROVAL` status is reported verbatim.
- `create_dispute` → `SAFETY_NOTES` forbids promising refunds or claiming
  approval; actual `DisputeStatus` reported as returned.
- Both are submission-only: no status mutation is possible through these
  tools.

## 5. Groq integration

Reuses `GroqLLMClient` unchanged (`groq==1.7.0`, env-configured). Two calls
per operation: JSON plan + synthesis. `SAFETY_NOTES` are deterministic
prompt content keyed by tool name — the LLM cannot omit or soften them
for the six operations.

## 6. Error handling

| Failure | Result |
|---|---|
| Missing/admin auth | `UnauthorizedError`/`ForbiddenError` propagate |
| Missing required args | `AWAITING_CLARIFICATION` + friendly labels |
| Invalid args (UUID/amount/currency/enum/length/unknown) | `FAILED`, pre-network |
| Read-only/admin/confirm/unknown tool proposed | `FAILED`, pre-network |
| MCP auth/unavailable/protocol | `FAILED` + safe message |
| Tool `is_error` (dup beneficiary, bad state, insufficient funds…) | `FAILED` + backend message |
| Groq plan/synth failure | `FAILED` / honest fallback respectively |

## 7. Tests — `tests/unit/test_phase6_5_banking_operations.py` (44)

- **Intents (10):** all six operations + decline + clarify.
- **Permissions (5):** six tools reachable; read-only, admin, confirm,
  unknown rejected pre-network.
- **Validation (9):** missing→clarify, bad UUID/amount/currency/enum/
  identity injection/length bounds, boundary amount accepted.
- **Transfer safety (3):** reference-not-execution, safety note in prompt,
  failed prepare produces no success state.
- **Card/dispute safety (3):** pending-approval notes, status passthrough,
  note coverage = all write tools.
- **Auth (4):** fail-closed, admin rejection, token-free state,
  concurrent isolation.
- **Errors (8):** Groq/MCP error matrix, backend business errors,
  unexpected payload tolerance, synth fallback, empty request.
- **Graph (1):** end-to-end subgraph execution.

## 8. Results

- New suite: **44 passed**.
- Backend: **207 passed, 33 skipped** (PG-gated; unchanged).
- MCP: **34 passed, 39 skipped** (unchanged). Phase 6.4 suite still green.

## 9. Limitations / deferred

- **No confirmation workflow** — `pending_transfer_*` fields are stored
  but nothing resumes them; the interrupt/resume + in-process
  `confirm_and_execute_transfer` boundary is Phase 6.6+ per the 6.1
  design.
- Single-turn; multi-turn clarification loops need the Coordinator.
- Safety notes are prompt-level guarantees backed by the fact that no
  confirm/execute tool exists — a post-synthesis assertion on forbidden
  phrasing ("has been sent/executed") is possible future hardening.
- No live Groq/MCP validation; fakes only.
- `is_internal`/`internal_account_id` beneficiary linking is validated
  for shape only — ownership rules stay in backend services.
