# Phase 6.1 — LangGraph State Design

Status: **DESIGN ONLY**. Defines the shared `BankingState` and the rules governing what may be checkpointed.

## 1. State partitioning principles

The state is split into four layers with different persistence and trust rules:

| Layer | Contents | Persisted? | Mutability |
|---|---|---|---|
| **Conversation state** | message history, intent, workflow status, pending clarification | Yes (checkpoint) | graph-managed |
| **Workflow state** | prepared transfer ref, pending action, step counters | Yes (checkpoint) + business truth in PG | graph-managed |
| **Authentication context** | `AuthContext` (user_id, role, customer_id, pdi) + access token | **Runtime only — NEVER checkpointed** | request-scoped |
| **Sensitive business state** | transfer details, balances, dispute/card request IDs | **PostgreSQL only** — checkpoints store IDs, not payloads | service-owned |

Hard rule: **the access token never appears in any checkpointed field**. It lives in the per-invocation runtime context (LangGraph `RunnableConfig`/dependency injection), read by nodes at call time and discarded.

## 2. Proposed `BankingState` (TypedDict / Pydantic — Phase 6.2 chooses)

```python
class AgentIntent(str, Enum):
    ACCOUNT_QUERY = "ACCOUNT_QUERY"
    TRANSACTION_QUERY = "TRANSACTION_QUERY"
    TRANSFER_PREPARE = "TRANSFER_PREPARE"
    TRANSFER_CANCEL = "TRANSFER_CANCEL"
    BENEFICIARY_MANAGE = "BENEFICIARY_MANAGE"
    CARD_ACTION = "CARD_ACTION"
    DISPUTE_CREATE = "DISPUTE_CREATE"
    GENERAL = "GENERAL"
    CLARIFY = "CLARIFY"

class WorkflowStatus(str, Enum):
    INTAKE = "INTAKE"
    CLASSIFYING = "CLASSIFYING"
    ROUTED = "ROUTED"
    IN_PROGRESS = "IN_PROGRESS"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    AWAITING_CLARIFICATION = "AWAITING_CLARIFICATION"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"

class BankingState(TypedDict, total=False):
    # --- conversation ---
    messages: Annotated[list[BaseMessage], add_messages]   # LangGraph message channel
    user_request: str                                       # raw customer text
    detected_intent: AgentIntent | None
    intent_confidence: float | None
    selected_agent: Literal["account_intelligence", "banking_operations", "coordinator"] | None

    # --- workflow ---
    workflow_status: WorkflowStatus
    workflow_step: int
    pending_interrupt: dict | None      # {kind: "transfer_confirm"|"clarify", payload_ref: ...}
    pending_clarification_question: str | None

    # --- tool results (references + safe summaries, never tokens) ---
    tool_results: Annotated[list[ToolResult], operator.add]
    last_tool_error: str | None

    # --- business references (IDs only — details re-fetched from PG via MCP) ---
    pending_transfer_id: str | None
    pending_transfer_snapshot: dict | None   # echoed confirm fields ONLY (no secrets)
    affected_entity_id: str | None

    # --- output ---
    final_response: str | None
    error_info: dict | None            # {code, safe_message} — no internals
```

### `ToolResult` (proposed)

```python
class ToolResult(BaseModel):
    tool_name: str
    is_error: bool
    summary: str                  # LLM-safe one-line summary
    data_ref: str | None          # entity id / list digest — NOT full payloads
    raw: dict | None              # full MCP result; kept small, PII-minimized
```

## 3. Authentication context — NOT in state

```python
@dataclass(frozen=True)
class AgentAuthContext:
    """Runtime-only; injected per graph invocation, never checkpointed."""
    user_id: uuid.UUID
    role: str                     # BANKING_CLIENT expected for customer flows
    customer_id: uuid.UUID | None
    pdi: str | None
    access_token: str             # Bearer for BankingMcpClient; runtime only
```

Construction: from the verified JWT (`get_current_user` / `CurrentUserContext`) at the agent endpoint — **the LLM never supplies or sees the token**. Nodes access it via injected dependency (`Depends`-style or `RunnableConfig`), never via `BankingState` fields.

`customer_id=None` or `role != BANKING_CLIENT` → deterministic rejection before any node runs (mirrors `get_current_customer_id`).

## 4. Field-by-field rules

| Field | Rule |
|---|---|
| `messages` | Standard LangGraph channel; LLM-visible history. Strip/never store tokens or full PANs. |
| `user_request` | Raw text; may contain PII the customer typed — acceptable in conversation state, never logged to audit. |
| `detected_intent`/`confidence` | LLM output constrained to `AgentIntent` enum; confidence threshold routes to clarify. |
| `tool_results` | Append-only; `raw` payloads truncated/summarized for checkpoint size; secrets impossible by tool design. |
| `pending_transfer_snapshot` | Contains ONLY the fields `TransferConfirmRequest` requires (account_id, beneficiary_id, amount, currency, confirmation_version) — needed to render the confirmation prompt and later hand off. No token, no credentials. |
| `pending_interrupt` | `{kind, payload_ref}` — references, not embedded secrets. |
| `final_response` | Customer-facing text; composed by coordinator. |
| `error_info` | `{code, safe_message}` only — mirrors `AppException` codes; never stack traces. |

## 5. Checkpoint contents — explicit allowlist

What the Postgres checkpointer may persist (everything above EXCEPT):
- `access_token`, refresh tokens, password hashes, JWTs — **banned**
- Full card PANs/CVV — impossible (tools return masked only)
- Raw DB rows — tools return schemas; store IDs + summaries

Recommended enforcement: a `sanitize_state()` function run before checkpoint write (Phase 6.2) asserting no key matches a denylist (`token`, `secret`, `password`, `authorization`).

## 6. Sensitive business state — PostgreSQL remains truth

| Data | Truth location | Checkpoint holds |
|---|---|---|
| Transfer (prepared/confirmed/executed) | `transfers` table | `pending_transfer_id` only |
| Beneficiary | `beneficiaries` table | entity id in tool_results |
| Card / CardRequest | `cards`, `card_requests` | ids + status strings |
| Dispute | `disputes` table | id + status |
| Accounts/transactions | respective tables | ids + aggregates |
| Audit | `audit_log` (append-only) | never duplicated in state |

On resume after restart, the graph re-fetches authoritative state via MCP (`get_transfer_details` etc.) rather than trusting checkpointed copies — checkpoints are a resume hint, not a data source.

## 7. State transitions (workflow_status)

```
INTAKE → CLASSIFYING → ROUTED → IN_PROGRESS
   │                                    │
   │ (ambiguous)                  ┌─────┴──────────┐
   ▼                              ▼                ▼
AWAITING_CLARIFICATION      COMPLETED         FAILED
   │ (answer)                    ▲                │
   └──► CLASSIFYING              │                ▼
                                 │          error_info set
                    AWAITING_CONFIRMATION ──► (confirm/cancel) ──► COMPLETED/FAILED
```

## 8. Open decisions for Phase 6.2

1. TypedDict vs Pydantic state — TypedDict is LangGraph-idiomatic; Pydantic gives validation. Recommend TypedDict + pydantic `ToolResult`.
2. Whether `raw` tool payloads are checkpointed at all vs. re-fetch on resume — recommend storing only `data_ref` + `summary` to keep checkpoints small and PII-light.
3. Checkpointer choice (`langgraph-checkpoint-postgres` vs MemorySaver for dev) — see architecture doc §7.
