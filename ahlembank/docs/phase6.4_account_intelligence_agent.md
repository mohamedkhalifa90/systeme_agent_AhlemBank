# Phase 6.4 — Account Intelligence Agent

First specialized agent: read-only Q&A over accounts, balances,
transactions, beneficiaries, transfers, cards, and disputes — via Groq
(LLM, advisory) + `AgentMcpToolAdapter` (transport) + deterministic
validation. No Coordinator, no Banking Operations agent, no routing.

## 1. Architecture

```
backend/app/agents/
├── llm.py                        # NEW — GroqLLMClient + LLMError hierarchy
└── account_intelligence/
    ├── agent.py                  # NEW — AccountIntelligenceAgent.run()
    ├── prompts.py                # NEW — PLAN + SYNTH prompts, catalog text
    ├── tools.py                  # NEW — per-tool arg specs + validation
    ├── nodes.py                  # NEW — node factory + standalone subgraph
    └── __init__.py
```

Pipeline inside `agent.run(state)`:

1. `require_customer_agent_context()` — hard gate, fails closed.
2. Extract `user_request` (state field, else last human message).
3. **Plan (LLM):** `complete_json` → `{action, tool_name, arguments,
   clarification_question|response}`. Advisory only.
4. **Validate (code):** `validate_tool_call()` — catalog allowlist,
   read-only category, per-tool arg specs (uuid/enum/int/datetime),
   unknown-filter rejection, required-field detection.
   - `MissingToolArguments` → `AWAITING_CLARIFICATION` + question.
   - `ValidationError`/`ForbiddenError`/`NotFoundError` → `FAILED`.
5. **Invoke:** `AgentMcpToolAdapter.invoke()` → request-scoped JWT → MCP.
   `McpClientError` → `FAILED` with safe message.
   Tool-level `is_error` → `FAILED` carrying the tool's own summary.
6. **Synthesize (LLM):** `complete()` over the raw JSON payload
   (≤12k chars) + deterministic `pagination_note()` when
   `total_pages > page`. LLM failure → honest fallback, data still in state.

Graph surface: `build_account_intelligence_graph(agent, checkpointer)`
compiles `START → account_intelligence → END` for tests/direct use; the
future Coordinator embeds it as a node.

## 2. Groq integration

- `groq==1.7.0` (Aug 2026) — official `AsyncGroq` SDK, pinned in
  requirements.txt + pyproject.toml.
- Config: `GROQ_API_KEY` (`repr=False`), `GROQ_MODEL`
  (default `llama-3.3-70b-versatile`), `GROQ_TIMEOUT_SECONDS=30`.
- `GroqLLMClient.from_settings()` fails closed (`ServiceUnavailableError`)
  when the key is unset. Provider errors → `LLMUnavailableError` /
  `LLMResponseError` with safe messages — provider payloads (which may echo
  request data) are never propagated or logged beyond exception type.
- Two calls per request: `complete_json` (plan, `json_object` mode,
  temp 0.2) and `complete` (synthesis). Both single-turn; conversation
  history is intentionally not sent yet (multi-turn arrives with the
  Coordinator).

## 3. Tool access

- Only the 13 `ACCOUNT_INTELLIGENCE` catalog tools are reachable —
  `validate_tool_call` rejects write tools (`create_beneficiary`,
  `prepare_transfer`, …) with `ForbiddenError` **before** the adapter runs.
- Per-tool arg specs mirror the real MCP signatures exactly (verified
  against `mcp-server/banking_mcp/tools/*.py`): required UUIDs, enum
  coercion (`"transfer"`→`TRANSFER`), `page`/`page_size` bounds (1–100),
  ISO datetimes. Unknown arguments (e.g. `merchant_name`) → `ValidationError`.
- Identity keys remain blocked by the adapter denylist; the agent adds a
  second layer since unknown args are rejected earlier anyway.

## 4. Security

- Token path unchanged: ContextVar → `ctx.access_token` → per-call HTTP
  client. Never in state, prompts, args, logs, or exceptions.
- LLM is untrusted: action/tool/args re-validated; the LLM cannot select
  write tools, inject identity, or fabricate tool results (synthesis is
  bound to the retrieved payload).
- `AgentAuthContext` never enters `BankingState`; `pending_transfer_*`
  fields are untouched (Banking Operations territory).
- Fail-closed: no auth context → `UnauthorizedError` before any LLM/MCP
  call; non-customer → `ForbiddenError`.

## 5. Financial accuracy

- Amounts/currency pass through as backend strings — the synthesis prompt
  forbids recomputation and the agent never parses money into floats.
- `pagination_note()` deterministically flags partial pages to the LLM
  ("never present partial figures as complete totals").
- Empty results stay empty (`items: []`); the prompt forbids reading them
  as zero balances.
- On tool error the agent reports the tool's own safe summary — no
  fabrication; on synth-LLM failure it returns an honest fallback while
  preserving `tool_results` for audit.

## 6. Error handling matrix

| Failure | Result |
|---|---|
| Missing/invalid auth | `UnauthorizedError`/`ForbiddenError` propagate (fail closed) |
| Groq unconfigured/API/parse | `FAILED` + generic safe response |
| MCP auth/unavailable/tool/protocol | `FAILED` + generic safe response |
| Tool `is_error` | `FAILED` + tool summary in response |
| Missing required arg | `AWAITING_CLARIFICATION` + question |
| Unsupported request | `COMPLETED` + polite decline (no tool call) |
| Synth LLM failure | `COMPLETED` + honest fallback, results preserved |

## 7. Tests — `tests/unit/test_phase6_4_account_intelligence.py` (37)

- **Intents (10):** balance/transactions/detail/beneficiary/transfer/card/
  dispute requests → correct tool+args; decline; clarify.
- **Restrictions (4):** write tools, unknown tools, identity args rejected
  pre-network; arg-spec coverage equals read-only catalog.
- **Auth (5):** fail-closed, admin rejection, token delivery, concurrent
  isolation.
- **Args (6):** missing→clarify, unsupported filter, bad UUID/enum/page
  bounds, `MissingToolArguments` contract.
- **Accuracy/state (4):** payload preservation, empty≠zero, token-free
  `assert_state_safe`, sensitive fields untouched.
- **Errors (7):** Groq down/bad-JSON, MCP down/auth/tool errors, tool-level
  error, synth fallback, empty request.
- **Graph (1):** end-to-end `ainvoke` through the compiled subgraph.

## 8. Results

- New suite: **37 passed**.
- Backend: **163 passed, 33 skipped** (PG-gated; unchanged).
- MCP: **34 passed, 39 skipped** (unchanged).

## 9. Limitations / deferred

- Single-turn only — multi-turn conversation memory arrives with the
  Coordinator (messages channel exists but isn't fed to the LLM yet).
- No live Groq validation — all tests use fakes; first real-key run should
  sanity-check plan JSON compliance and synthesis quality.
- Synthesis is prompt-bound for pagination/precision honesty; a
  deterministic post-check (e.g., rejecting totals computed over partial
  pages) is a possible hardening step.
- `data_ref` population and entity linking deferred to Coordinator.
- Agent isn't reachable via HTTP — no endpoint by design this phase.
