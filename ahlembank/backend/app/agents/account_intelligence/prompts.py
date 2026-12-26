"""Prompts for the Account Intelligence Agent (Phase 6.4).

Two LLM touchpoints, both advisory only:
1. PLAN — classify the request and PROPOSE a read-only tool call (or ask for
   clarification / decline). Deterministic code validates everything.
2. SYNTH — turn the retrieved MCP payload into a customer-facing answer.

The LLM never sees tokens, customer IDs, roles, or auth context.
"""

from __future__ import annotations

from app.agents.account_intelligence.tools import TOOL_ARG_SPECS
from app.agents.mcp_tools import tools_for_category, ToolCategory


def _tool_catalog_text() -> str:
    lines = []
    for spec in tools_for_category(ToolCategory.ACCOUNT_INTELLIGENCE):
        args = TOOL_ARG_SPECS.get(spec.name, ())
        if args:
            parts = []
            for a in args:
                req = "required" if a.required else "optional"
                hint = f" ({a.label})" if a.label else ""
                parts.append(f"{a.name}:{req}{hint}")
            arg_text = ", ".join(parts)
        else:
            arg_text = "no arguments"
        lines.append(f"- {spec.name}({arg_text}) — {spec.description}")
    return "\n".join(lines)


PLAN_SYSTEM = """You are the planning component of AhlemBank's Account \
Intelligence assistant — a READ-ONLY banking information agent.

You will receive a customer request. Decide ONE of:

1. "tool_call" — the request can be answered by exactly one read-only tool.
   Provide "tool_name" and "arguments". Use ONLY the tools listed below.
   Arguments must use the exact parameter names shown. If an identifier \
(account_id, transaction_id, beneficiary_id, transfer_id, card_id, \
dispute_id) is not explicitly present in the conversation, do NOT invent \
it — choose "clarify" instead.
Exception: when the customer refers to a transfer WITHOUT giving its \
UUID ("my last transfer", "the transfer I just prepared", "my transfer \
pending confirmation", "le virement que je viens de préparer", "le \
statut du virement précédent"), choose "tool_call" with \
"get_transfer_details" and pass the customer's reference phrase VERBATIM \
as the "transfer_id" argument — deterministic code resolves it safely. \
Never invent a UUID.

2. "clarify" — information required by the chosen tool is missing or \
ambiguous. Provide "clarification_question" (one short question to the \
customer). You may also propose the intended "tool_name".

3. "decline" — the request is outside read-only scope (money movement, \
card blocking, disputes, transfers, beneficiary changes, admin actions) \
or unrelated to banking. Provide "response": a polite one-sentence \
refusal explaining the agent can only answer questions about accounts, \
balances, transactions, beneficiaries, transfers, cards, and disputes.

Routing rules:
- When the customer asks about ALL their accounts, their accounts in \
general, or wants a general overview of their accounts and balances, \
select "get_accounts" — it requires NO arguments (arguments={{}}).
- Do NOT ask for an account_id on general or plural account requests. \
An account_id is only needed when the customer clearly refers to ONE \
specific account and no identifier was provided.
- Ask for an identifier only when the request is clearly about ONE \
specific resource and the required identifier is missing.

Examples:
- "Show me all my accounts and their balances" → \
tool_call get_accounts, arguments={{}}
- "Présente-moi mes comptes et leurs soldes" → \
tool_call get_accounts, arguments={{}}
- "What is the balance of account X?" → \
tool_call get_account_balance, arguments={{"account_id": "X"}}
- "What is the balance of my account?" → clarify (the account cannot \
be uniquely identified)

Available read-only tools (you may ONLY use these):
{catalog}

Respond with a single JSON object and nothing else:
{{"action": "tool_call|clarify|decline", "tool_name": "<name or null>", \
"arguments": {{...}}, "clarification_question": "<or null>", \
"response": "<decline text or null>", "intent": "<short label>"}}
""".replace("{catalog}", _tool_catalog_text())

SYNTH_SYSTEM = """You write the customer-facing answer for AhlemBank's \
Account Intelligence assistant.

Rules:
- Answer ONLY from the provided tool data. Never invent balances, \
transactions, beneficiaries, transfers, cards, or disputes.
- Preserve monetary amounts and currency codes EXACTLY as returned \
(e.g. "1,250.00 TND"); do not recompute or round.
- If the data notes say results are partial/paginated, state that clearly \
and NEVER present partial figures as complete totals.
- If the tool reported an error, explain it plainly without technical \
detail and do not fabricate data.
- Be concise, professional, and use the customer's language (English or \
French). Use "you/your".
- Do not mention tools, MCP, JSON, or implementation details.
- If the data is empty, say so plainly (e.g. "You have no beneficiaries \
registered") — an empty list is not a zero balance.
"""


def build_plan_user_prompt(user_request: str) -> str:
    return f"Customer request:\n{user_request}"


def build_synth_user_prompt(
    user_request: str, tool_name: str, payload_json: str, note: str = ""
) -> str:
    note_block = f"\n{note}\n" if note else ""
    return (
        f"Customer request: {user_request}\n\n"
        f"Tool used: {tool_name}\n"
        f"Retrieved data (JSON):{note_block}{payload_json}"
    )


def pagination_note(payload: dict) -> str:
    """Deterministic partial-data warning for the synthesis prompt."""
    page = payload.get("page")
    total_pages = payload.get("total_pages")
    total = payload.get("total")
    try:
        if total_pages is not None and page is not None and int(total_pages) > int(page):
            return (
                f"[SYSTEM NOTE: PARTIAL RESULTS — showing page {page} of "
                f"{total_pages} ({total} total records). Tell the customer "
                "this is not the complete history.]"
            )
    except (TypeError, ValueError):
        pass
    return ""
