# Phase 6.6 — Coordinator Agent & Multi-Agent Orchestration

The Coordinator is the entry point of the agentic system: it classifies the
customer request (Groq, advisory), validates the decision deterministically,
and routes to exactly one of the two specialist subgraphs. It never calls
MCP tools, never sees tokens or identity, and never fabricates results.

## 1. Architecture

```
backend/app/agents/coordinator/
├── classifier.py   # resolve_classification() — deterministic validation
├── prompts.py      # CLASSIFY_SYSTEM prompt + examples
└── nodes.py        # classify_node, route_after_classify, synthesis_node,
                    # build_coordinator_graph()
```

### Final graph structure

```
START → intake → classify_intent ─┬─ account_intelligence (subgraph) ─┐
                                  ├─ banking_operations (subgraph) ──┤
                                  └─ END (clarify/unsupported/fail) ──┤
                                          specialists → synthesis → END
```

- `intake` — reused from `app/agents/graph.py`: validates
  `AgentAuthContext`, fails closed.
- `classify_intent` — async node: `GroqLLMClient.complete_json` →
  `resolve_classification()` → state update (`ROUTED` +
  `selected_agent`, or `AWAITING_CLARIFICATION` / `COMPLETED` /
  `FAILED`).
- `route_after_classify` — deterministic conditional edge; the only
  router. Maps `selected_agent` ∈ {`account_intelligence`,
  `banking_operations`} to subgraph nodes; everything else → END.
- Specialist nodes are the **compiled Phase 6.4/6.5 subgraphs** added
  natively via `add_node` — shared `BankingState` schema, correct reducer
  semantics, parent checkpointer governs persistence.
- `synthesis` — pass-through: specialists already produce the verified
  `final_response` and terminal status; the Coordinator guarantees a
  non-empty response and advances `workflow_step`.

`build_coordinator_graph(llm=..., account_intelligence=..., 
banking_operations=..., checkpointer=...)` accepts injected subgraphs
(tests/fakes) or builds production ones from settings when omitted.

## 2. Intent classification & routing

LLM output contract (strict JSON):
`{action: route|clarify|unsupported, intent, target_agent,
clarification_question, response, confidence}`.

`resolve_classification()` enforces:

- `action` ∈ {route, clarify, unsupported} — anything else → `failed`.
- `intent` must be a valid `AgentIntent` value — unknown values (e.g.
  `"HACK"`) → `failed`.
- `target_agent` must be exactly `account_intelligence` or
  `banking_operations`; invalid/missing values fall back to the
  unambiguous `INTENT_AGENT` map (ACCOUNT_QUERY/TRANSACTION_QUERY → AI;
  TRANSFER_PREPARE/TRANSFER_CANCEL/CARD_ACTION/DISPUTE_CREATE → Ops).
- `BENEFICIARY_MANAGE`, `GENERAL`, `CLARIFY`, or missing route info →
  **clarify, never guess**.
- Identity-shaped fields in the plan are ignored — `Classification`
  carries no identity at all.

The LLM proposes; code disposes — it cannot name arbitrary nodes, tools,
or identities.

## 3. State propagation

Same `BankingState` throughout: `user_request` flows in; specialists
append `tool_results`, set `final_response`, `pending_transfer_*`
references (6.5 design preserved), and terminal `workflow_status`.
`detected_intent`/`selected_agent` are set by the Coordinator for audit.
`assert_state_safe()` still guards all checkpoint writes.

## 4. Security boundaries

- **Auth:** `AgentAuthContext` stays in ContextVar; `intake` + every
  specialist re-validate via `require_customer_agent_context()`. Tokens
  never enter state, prompts, checkpoints, or logs.
- **Identity:** comes only from the context; the classifier output has no
  identity channel and specialists' adapters reject identity args.
- **Tools:** Coordinator has zero MCP surface (verified by test — no
  `call_tool`/adapter attributes). AI = 13 read tools; Ops = 6 write
  tools; enforced downstream by each agent's `validate_tool_call` +
  catalog allowlist.
- **No execution:** no confirm/execute tools exist; transfer prepare ≠
  execution; card/dispute remain pending-approval submissions.
- **Trust:** checkpoint state is orchestration-only; specialists
  re-fetch business data via MCP — the Coordinator treats nothing in
  state as authoritative.

## 5. Error handling

| Failure | Result |
|---|---|
| Missing/admin auth | `UnauthorizedError`/`ForbiddenError` propagate (fail closed) |
| Groq classify failure | `FAILED` + safe "couldn't understand" |
| Invalid/malformed classification | `FAILED` + safe rephrase prompt |
| Ambiguous/unsupported | `AWAITING_CLARIFICATION` / polite `COMPLETED` refusal — no subgraph invoked |
| Specialist MCP/LLM/tool failure | specialist returns `FAILED` state → synthesis passes it through |
| Unexpected specialist exception | propagates (LangGraph standard; agents already convert expected errors to FAILED states) |

## 6. Tests — `tests/unit/test_phase6_6_coordinator.py` (32)

- **Classifier (10):** route/clarify/unsupported resolution, invalid
  action/intent/target, intent-map fallback, ambiguity→clarify.
- **Graph routing (8):** AI vs Ops routing per intent, clarify,
  unsupported, invalid classification, missing route info.
- **Real subgraph integration (3):** compiled 6.4/6.5 subgraphs execute
  end-to-end through the parent; tool calls land on the correct client;
  state (`detected_intent`, `selected_agent`, `final_response`,
  `tool_results`) propagates.
- **Security (6):** no MCP surface on coordinator, identity injection
  ignored, token-free `assert_state_safe` state, fail-closed auth, admin
  rejection, concurrent token isolation.
- **Errors (4):** classify LLM failure, specialist FAILED propagation,
  MCP-unavailable inside specialist, router safe-default.
- **Regression (1):** intent→agent map integrity.

## 7. Results

- New suite: **32 passed**.
- Backend: **240 passed, 33 skipped** (PG-gated; unchanged).
- MCP: **34 passed, 39 skipped** (unchanged). All 6.2–6.5 suites green.

## 8. Limitations / deferred

- **Single-turn** — clarification answers don't resume a pending thread;
  multi-turn conversation + interrupt/resume (transfer confirmation) is
  the next phase per the 6.1 workflow design.
- Synthesis is pass-through by design — no coordinator-level LLM polish
  of specialist answers (avoids double-generation and keeps verified
  text authoritative).
- `BENEFICIARY_MANAGE` relies on the LLM's `target_agent` for view-vs-act;
  wrong guesses degrade to the specialist's own clarify/decline paths —
  safe but worth watching in live testing.
- No agent HTTP endpoint yet; graph is invoked programmatically.
- No live Groq/MCP validation — all tests use fakes.
