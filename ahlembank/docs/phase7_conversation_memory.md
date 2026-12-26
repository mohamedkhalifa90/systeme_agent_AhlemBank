# Phase 7.2 — Conversation & Memory Foundations

First step of Phase 7: persistent customer conversations on top of the
existing `Conversation`/`Message` models. This phase delivers the data,
service, schema, mapping, and HTTP layers **only** — no message-sending
endpoint, no LangGraph invocation, no agent changes.

## 1. Scope delivered

| Layer | File |
|---|---|
| Models (pre-existing) | `backend/app/memory/short_term/models.py` |
| Repository | `backend/app/memory/short_term/repository.py` |
| Service | `backend/app/memory/short_term/service.py` |
| Schemas | `backend/app/memory/short_term/schemas.py` |
| DB ↔ LangChain mapping | `backend/app/memory/short_term/mapping.py` |
| Router | `backend/app/memory/short_term/router.py` |
| Aggregator | `backend/app/api/router.py` (`conversations_router`) |

## 2. Endpoints

All under `/api/v1`, all require `BANKING_CLIENT` (JWT → DB via
`CurrentCustomerId`). Foreign conversations resolve to **404** — never
403 — so existence never leaks across customers.

| Method | Path | Description |
|---|---|---|
| POST | `/conversations` | Create conversation. Body `{title?}` (≤200 chars, blank → `"New conversation"`). 201 → `ConversationResponse`. |
| GET | `/conversations?page=&page_size=` | Paginated list (default 20, max 100), newest first. `ConversationListResponse`. |
| GET | `/conversations/{id}/messages?limit=` | Chronological history (`created_at, id` asc). `MessageListResponse`. `limit` ≤ 500. |
| DELETE | `/conversations/{id}` | Delete conversation + messages (ORM cascade `delete-orphan`). 204. |

`customer_id` is never accepted from the client and never exposed in
responses.

## 3. Data model (unchanged)

- `Conversation`: `id` UUID PK, `customer_id` FK→customers (RESTRICT,
  indexed), `title` (1–200, `btrim <> ''` CHECK), `created_at`/`updated_at`.
- `Message`: `id` UUID PK, `conversation_id` FK→conversations
  (**CASCADE**), `role` native PG enum (`USER`/`ASSISTANT`/`SYSTEM`),
  `content` Text (`btrim <> ''` CHECK), `created_at` (indexed).
- No migration was needed — tables already existed via the initial
  schema. No new columns, no Redis, no vector memory.

## 4. Mapping DB ↔ LangChain

`mapping.py` converts values only:

- `to_base_message(s)` — `USER→HumanMessage`, `ASSISTANT→AIMessage`,
  `SYSTEM→SystemMessage` (chronological order preserved).
- `role_for_base_message()` — inverse mapping for persisting turns;
  unknown types (e.g. `ToolMessage`) map to `ASSISTANT`.
- `service.message_from_turn()` — builds (does not persist) a validated
  `Message` row; rejects blank content eagerly.

## 5. LangGraph boundary (important)

Per the approved plan, **nothing in this phase invokes the graph or
injects history into a checkpointed thread**:

- `BankingState.messages` already uses the `add_messages` reducer;
  re-sending DB history into a thread that already holds a checkpoint
  would duplicate entries.
- The future chat pipeline must decide per-thread whether history comes
  from the checkpoint or from a bounded DB read — multi-turn
  clarification (`AWAITING_CLARIFICATION` → answer) is a separate step.
- Convention reserved: `thread_id = str(conversation.id)` — no mapping
  table required.

## 6. Security

- Ownership enforced twice: `CurrentCustomerId` (JWT→DB, never request
  input) + `customer_id` in every repository WHERE clause.
- 404 (not 403) for foreign resources; list queries are customer-scoped
  in SQL.
- No tokens/secrets in `Message.content` by construction; the future
  pipeline must keep it that way (assert via `assert_state_safe`
  conventions before persisting assistant output).
- Rate limiting: same posture as other customer routers (none added —
  consistent with existing banking routers).

## 7. Tests

- **Unit** `tests/unit/test_phase7_conversations.py` — 10 tests:
  mapping roles/roundtrip, create defaults/validation, pagination +
  isolation, chronological history, foreign 404 on read/delete,
  `message_from_turn` blank rejection. In-memory fakes; no DB.
- **Integration PG** `tests/integration/test_phase7_conversations_db.py`
  — 2 tests, skipped without `TEST_DATABASE_URL`/`DATABASE_URL`:
  full CRUD + ownership isolation between two seeded customers +
  cascade delete verified in DB; message ordering + `limit` param.
  `join_transaction_mode="create_savepoint"` → clean rollback.

## 8. Phase 7.3 — ConversationChatService & Coordinator integration

`POST /api/v1/conversations/{id}/messages` connects a persisted
conversation to the real Coordinator graph.

### New components

| Layer | File |
|---|---|
| Chat service | `backend/app/memory/short_term/chat_service.py` |
| Agent auth dep | `get_agent_auth_context` / `CurrentAgentAuth` in `app/api/dependencies.py` |
| Schemas | `ChatMessageCreateRequest`, `ChatTurnResponse` in `schemas.py` |
| Endpoint | `POST /{id}/messages` in `router.py` (+ injectable `get_chat_service`) |

### Request flow (`ConversationChatService.send_message`)

1. Ownership via `get_by_id_for_customer` → **404** for foreign.
2. `message_from_turn(USER)` → `db.commit()` **before** any graph work —
   the USER message can never be lost.
3. `thread_id = str(conversation.id)` — stable across turns; no mapping
   table needed.
4. Per-conversation `asyncio.Lock` (in-process only — see limits).
5. `graph.aget_state(config)` reads the checkpoint; when the previous
   turn ended `AWAITING_CLARIFICATION`, the pending question is composed
   into `user_request` (`"Assistant asked: …\nCustomer reply: …"`) so
   short answers stay interpretable. DB history is **never** re-injected.
6. `graph.ainvoke({"user_request", "messages": [HumanMessage(new)]})` —
   `add_messages` appends only the new message (no duplication).
7. `AgentAuthContext` bound via ContextVar, **reset in `finally`** —
   also on exception. The raw Bearer token comes from
   `get_agent_auth_context` (JWT verify + DB identity + BANKING_CLIENT
   gate) and is forwarded to MCP only; never persisted.
8. ASSISTANT message persisted from `final_response` for every known
   terminal status; fallback text when absent.

### Status → HTTP mapping (decided policy)

| Graph result | Persistence | HTTP |
|---|---|---|
| `COMPLETED` | USER + ASSISTANT | 201 |
| `AWAITING_CLARIFICATION` | USER + question as ASSISTANT | 201 (+ `clarification_question`) |
| `FAILED` | USER + `final_response`/fallback ASSISTANT | 201 (`workflow_status=FAILED`) |
| Unexpected exception | USER kept; **no** synthetic ASSISTANT | 500 (logged, token-free) |

### Multi-turn & checkpoint safety

- Checkpoint (`AGENT_CHECKPOINT_BACKEND`: memory|postgres) holds
  orchestration state only; `BankingState` never contains tokens
  (`assert_state_safe` denylist + `AgentAuthContext` is ContextVar-only).
- Only the new `HumanMessage` enters `state["messages"]` per turn —
  prior turns live in the checkpoint, display history lives in DB.
- `user_request` is always supplied fresh (checkpoint channels persist
  otherwise).

### Concurrency limits (documented, not solved)

- `_CONVERSATION_LOCKS` serializes turns **within one worker process
  only**. It does NOT coordinate across multiple workers/instances — a
  distributed lock would be needed for that (deferred: no demonstrated
  need).
- The lock dict grows with distinct conversations; bounded in practice,
  revisit if it becomes a problem.
- No idempotency key: a client retry can duplicate a turn (USER+ASSISTANT).

### Tests

- **Unit** `tests/unit/test_phase7_3_chat.py` — 7 tests: COMPLETED /
  clarify→multi-turn composition / FAILED / FAILED fallback / exception
  propagation + ContextVar reset + USER preserved / foreign 404 / blank
  rejection; verifies `thread_id == conversation.id`, single
  HumanMessage injection, token bound during invoke.
- **Integration PG** `tests/integration/test_phase7_3_chat_db.py` —
  2 tests with the real endpoint + repositories + service and a fake
  graph injected via `get_chat_service` override: full turn persistence
  + ordering + cross-customer 404 (row count unchanged) + 422 on blank.

## 9. Multi-turn clarification — `pending_operation` (context-loss fix)

Bug fixed: clarification turns used to drop the original request and all
previously collected arguments, so "Le montant est de 200 TND" after two
clarifications lost the transfer intent entirely.

### Structure (checkpointed in `BankingState.pending_operation`)

```python
{
  "intent": "TRANSFER_PREPARE",        # AgentIntent value, str
  "target_agent": "banking_operations",
  "tool_name": "prepare_transfer",     # None until a tool is chosen
  "collected_args": {...},             # RAW customer-provided args so far
  "missing_args": ["amount"],          # required args still absent
  "question": "Quel montant…?",        # last clarification asked
  "original_request": "Je souhaite…",  # write-once, never overwritten
}
```

Helpers: `app/agents/pending_operation.py` (`build_pending_update`,
`clear_pending_update`, `get_pending_operation`, `as_intent`,
`intent_value`).

### Lifecycle

- **Populate**: specialist `_clarify`/`MissingToolArguments`/early
  reference-resolution stops and LLM `clarify` plans write
  `pending_operation` (via `_pending_for_args`/`_pending_for_plan` in
  `banking_operations/agent.py`); coordinator clarifies update the
  question only. `PLAN_SYSTEM` instructs the planner to emit every
  already-known argument even when clarifying, so `collected_args`
  captures partial parameters (e.g. amount) on the first turn.
- **Compose**: `ConversationChatService._compose_user_request` injects
  `Original request:` + `Assistant asked:` + `Already provided:` +
  `Customer reply:` into `user_request` — bounded, no DB history replay.
- **Resume (deterministic)**: `classify_node` — when `pending_operation`
  has a `target_agent` and the classifier returns `clarify`/`failed`,
  the pending route is resumed WITHOUT trusting the LLM outcome. When it
  routes to the SAME `target_agent`, pending is preserved unless the
  classifier asserts a *concrete different* intent (null / GENERAL /
  CLARIFY intents are unasserted and never count as topic change); the
  pending intent is then restored deterministically. A different agent
  or a concrete different intent clears `pending_operation`.
- **Merge**: `_merge_pending_args` merges `collected_args` with newly
  planned args when `pending.tool_name` is `None` (clarify plan that
  omitted it) or equals the planned tool — a different concrete
  `tool_name` is a topic change and does not merge. Fresh non-empty
  arguments win; empty values never erase collected data; unknown keys
  are preserved so `validate_tool_call` still rejects them.
- **Revalidation**: merged args always go through entity resolution
  (account/beneficiary/card lookups) + `validate_tool_call` —
  checkpointed values are never trusted.
- **Clear**: on any actual tool invocation result (success or tool
  error), on `decline`, on `unsupported`, and on a confident route to a
  different agent/intent (topic change).
- **Preserve**: ambiguous classifier outcomes never erase pending
  context; FAILED pre-invocation keeps collected args for retry.

### Security

- `pending_operation` holds customer-provided business data only
  (account numbers, names, amounts) — no tokens, credentials,
  `customer_id`, `user_id`, `role`, `reviewer_id` (test-enforced via
  `assert_state_safe` + explicit blob checks).
- Identity keys remain blocked by the adapter denylist + arg-spec
  filtering (`_filter_spec_args` keeps only declared tool arguments).
- No `confirm_transfer`/`execute_transfer` tool exists or was added;
  `prepare_transfer` still only reaches `PENDING_CLIENT_CONFIRMATION`.

### Known limitations

- Resume granularity is per-tool: two sequential transfers of the same
  type share collected args until a terminal clears them (the explicit
  customer confirmation step revalidates everything anyway).
- Argument capture still depends on the planner emitting partial
  `arguments` on clarify — the prompt now requires it, but a planner
  that ignores it yields empty `collected_args` (graceful: the pending
  question + original request still reach the next turn's prompts).
- The composed `user_request` format (`Original request:` /
  `Assistant asked:` / `Already provided:` / `Customer reply:`) is
  service-side; specialists see it as plain text.
- Account Intelligence clarifies do not yet populate
  `pending_operation` (question-only fallback still applies).
- `original_request`/args live in the checkpoint — with
  `AGENT_CHECKPOINT_BACKEND=memory` they are lost on restart (DB history
  remains the durable record).

## 10. Known gaps / next steps

- ~~No `POST /conversations/{id}/messages`~~ — delivered in 7.3.
- Ordering relies on `created_at` + `id`; same-transaction bulk inserts
  can tie (tests set explicit timestamps). A monotonic sequence column
  could be added later if needed — deferred, no migration now.
- No soft-delete/archive; DELETE is hard (CASCADE). Revisit if audit
  requirements emerge.
- Long-term memory (`app/memory/long_term/`) intentionally untouched.

## 11. Phase 7.5 — Interrupted workflow recovery (restart)

With `AGENT_CHECKPOINT_BACKEND=postgres`, `pending_operation`,
`workflow_status` and `pending_clarification_question` live in the
LangGraph checkpoint tables — they survive a FastAPI restart because the
lifespan-managed `AsyncPostgresSaver` (`start_agent_checkpointer`) is
recreated at startup and reads the same `thread_id = conversation.id`.

`tests/integration/test_phase7_5_restart_db.py` proves the nominal
restart path end-to-end on real PostgreSQL checkpoints:

1. Turn 1 "virement de 300 TND" → clarify; `pending_operation` holds
   `original_request`, `intent=TRANSFER_PREPARE`, `amount=300`.
2. `stop_agent_checkpointer()` → `start_agent_checkpointer()` creates a
   genuinely NEW saver instance; a NEW `ConversationChatService` is built.
3. Turn 2 supplies account + beneficiary → deterministic resume merges
   `amount=300` with the fresh references → entity resolution →
   `prepare_transfer` invoked exactly once →
   `PENDING_CLIENT_CONFIRMATION`. Pending cleared; 4 messages persisted.

Scope of the proof: **nominal restart recovery** (clean shutdown between
turns). It does NOT cover crash recovery in the middle of an MCP write —
if the process dies after `prepare_transfer` reaches the backend but
before the final checkpoint, a resumed turn may re-plan the same call;
`idempotency_key` exists in the tool spec but is not yet generated by the
agent (known limitation, deferred).
