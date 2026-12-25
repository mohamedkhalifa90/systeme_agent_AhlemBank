"""Live end-to-end smoke test for the Account Intelligence Agent.

Executes the REAL chain with no mocks:

    Groq LLM → AccountIntelligenceAgent → AgentMcpToolAdapter
        → BankingMcpClient → MCP Server (Streamable HTTP)
        → backend services → PostgreSQL

Prerequisites (all already configured in the root .env):
  - GROQ_API_KEY / GROQ_MODEL
  - MCP_SERVER_URL  (e.g. http://127.0.0.1:8001/mcp)
  - MCP server running and reachable
  - FastAPI/PostgreSQL running; a BANKING_CLIENT access token
    (obtain via POST /api/v1/auth/login or your usual flow)

Run from the backend directory:

    ..venv\\Scripts\\python.exe scripts\\test_account_intelligence_e2e.py

The script asks for the access token interactively (getpass — never
echoed, logged, or persisted). The token is verified with the existing
decode_access_token(), the identity is resolved from the database via
resolve_current_user_context(), and AgentAuthContext is bound through the
ContextVar for the duration of agent.run() only.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Add the backend root to Python's import path BEFORE importing app.
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

# Register all SQLAlchemy models before database access.
import app.core.model_registry  # noqa: F401

import asyncio
import getpass
import traceback

from app.agents.account_intelligence.agent import AccountIntelligenceAgent
from app.agents.auth import (
    AgentAuthContext,
    reset_agent_auth_context,
    set_agent_auth_context,
)
from app.agents.llm import GroqLLMClient
from app.agents.mcp_adapter import AgentMcpToolAdapter
from app.agents.state import BankingState, WorkflowStatus
from app.api.dependencies import resolve_current_user_context
from app.core.config import get_settings
from app.core.database import get_session_factory
from app.core.exceptions import AppException
from app.identity.jwt_handler import decode_access_token
from app.mcp.client import McpClientError
REQUEST = "Quel est le solde du compte TN-UNKNOWN-999 ?"


async def _run_agent(agent: AccountIntelligenceAgent, state: BankingState):
    return await agent.run(state)


def main() -> int:
    print("AhlemBank — Account Intelligence Agent E2E test")
    print(f"Request: {REQUEST}\n")

    # --- 1. Interactive token capture (never stored/printed) ---
    token = getpass.getpass("Paste BANKING_CLIENT access token: ").strip()
    if not token:
        print("ERROR: empty token.")
        return 2

    settings = get_settings()
    if not settings.MCP_SERVER_URL:
        print("ERROR: MCP_SERVER_URL is not configured.")
        return 2

    # --- 2. Verify JWT + resolve identity from the DATABASE ---
    try:
        claims = decode_access_token(token, settings)
    except AppException as exc:
        print(f"ERROR: token rejected — {exc.message}")
        return 2
    except Exception:
        print("ERROR: token could not be verified.")
        return 2

    session_factory = get_session_factory()
    db = session_factory()
    try:
        user_ctx = resolve_current_user_context(claims, db)
    except AppException as exc:
        print(f"ERROR: {exc.message}")
        return 2
    finally:
        db.close()

    if user_ctx.role != "BANKING_CLIENT" or user_ctx.customer_id is None:
        print("ERROR: token does not belong to an active retail customer.")
        return 2

    print(f"Authenticated customer context resolved "
          f"(role={user_ctx.role}, customer_id={user_ctx.customer_id})\n")

    # --- 3. Build agent from existing infrastructure ---
    try:
        llm = GroqLLMClient.from_settings()
        adapter = AgentMcpToolAdapter.from_settings()
    except AppException as exc:
        print(f"ERROR: agent dependencies not configured — {exc.message}")
        return 2

    agent = AccountIntelligenceAgent(llm=llm, adapter=adapter)

    # --- 4. Bind request-scoped auth context and run the real agent ---
    ctx = AgentAuthContext(
        user_id=user_ctx.user_id,
        role=user_ctx.role,
        access_token=token,          # used only inside this call
        customer_id=user_ctx.customer_id,
        pdi=user_ctx.pdi,
    )
    cv = set_agent_auth_context(ctx)
    try:
        result = asyncio.run(_run_agent(agent, {"user_request": REQUEST}))
    except (McpClientError, AppException) as exc:
        print(f"ERROR: agent execution failed — {exc}")
        return 1
    except Exception as exc:
        # traceback.print_exception renders ExceptionGroup sub-exceptions
        # recursively (Python 3.11+). Tracebacks contain code paths and
        # exception messages only — the token lives solely in ctx and is
        # never referenced by frames on this path.
        print("ERROR: unexpected failure — full traceback:")
        traceback.print_exception(exc)
        return 1
    finally:
        reset_agent_auth_context(cv)
        del token, ctx  # best-effort hygiene; never printed

    # --- 5. Report (no credentials, no tokens) ---
    print("=== Agent result ===")
    print(f"workflow_status : {result.get('workflow_status')}")
    print(f"workflow_step   : {result.get('workflow_step')}")
    print(f"detected_intent : {result.get('detected_intent')}")
    tools = [t.tool_name for t in result.get("tool_results") or []]
    print(f"tools invoked   : {tools or 'none'}")
    if result.get("error_info"):
        print(f"error_info      : {result['error_info']}")
    print(f"\nfinal_response  :\n{result.get('final_response')}")
    return 0 if result.get("workflow_status") == WorkflowStatus.COMPLETED else 1


if __name__ == "__main__":
    raise SystemExit(main())
