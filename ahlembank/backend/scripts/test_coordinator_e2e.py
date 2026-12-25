"""Live end-to-end smoke test for the full Coordinator graph (Phase 6.6).

Executes the REAL chain with no mocks:

    Groq LLM → Coordinator graph (intake → classify_intent → route)
        → Account Intelligence subgraph → AgentMcpToolAdapter
        → BankingMcpClient → MCP Server → backend services → PostgreSQL
        → synthesis → END

Prerequisites (all already configured in the root .env):
  - GROQ_API_KEY / GROQ_MODEL
  - MCP_SERVER_URL  (e.g. http://127.0.0.1:8001/mcp)
  - MCP server running and reachable
  - PostgreSQL running; a BANKING_CLIENT access token
    (obtain via POST /api/v1/auth/login or your usual flow)

Run from the backend directory:

    ..venv\\Scripts\\python.exe scripts\\test_coordinator_e2e.py
    ..venv\\Scripts\\python.exe scripts\\test_coordinator_e2e.py "Question personnalisée ?"
    $env:E2E_REQUEST="Question personnalisée ?"   # alternative

The script asks for the access token interactively (getpass — never
echoed, logged, or persisted). The token is verified with the existing
decode_access_token(), the identity is resolved from the database via
resolve_current_user_context(), and AgentAuthContext is bound through the
ContextVar for the duration of the graph invocation only.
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
import uuid

from app.agents.auth import (
    AgentAuthContext,
    reset_agent_auth_context,
    set_agent_auth_context,
)
from app.agents.checkpoints import open_agent_checkpointer
from app.agents.coordinator.nodes import build_coordinator_graph
from app.agents.llm import GroqLLMClient
from app.agents.state import WorkflowStatus
from app.api.dependencies import resolve_current_user_context
from app.core.config import get_settings
from app.core.database import get_session_factory
from app.core.exceptions import AppException
from app.identity.jwt_handler import decode_access_token
from app.mcp.client import McpClientError

DEFAULT_REQUEST = (
    "Bonjour, peux-tu me présenter mes comptes bancaires et leurs soldes ?"
)


def _request_from_args() -> str:
    """Optional custom request via CLI args or E2E_REQUEST env var.

    Usage: python scripts/test_coordinator_e2e.py "ma demande"
    Env:    E2E_REQUEST="ma demande"
    """
    import os

    if len(sys.argv) > 1:
        return " ".join(sys.argv[1:]).strip() or DEFAULT_REQUEST
    return os.environ.get("E2E_REQUEST", "").strip() or DEFAULT_REQUEST


REQUEST = _request_from_args()


async def _run_graph(graph, state: dict, thread_id: str):
    return await graph.ainvoke(
        state, config={"configurable": {"thread_id": thread_id}}
    )


def main() -> int:
    print("AhlemBank — Coordinator Agent E2E test (full graph)")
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
    if not settings.GROQ_API_KEY:
        print("ERROR: GROQ_API_KEY is not configured.")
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

    # --- 3. Build the REAL coordinator graph (classifier + both
    #        specialist subgraphs from settings; configured checkpointer) ---
    try:
        llm = GroqLLMClient.from_settings()
    except AppException as exc:
        print(f"ERROR: LLM not configured — {exc.message}")
        return 2

    # --- 4. Bind request-scoped auth context and invoke the graph ---
    ctx = AgentAuthContext(
        user_id=user_ctx.user_id,
        role=user_ctx.role,
        access_token=token,          # used only inside this call
        customer_id=user_ctx.customer_id,
        pdi=user_ctx.pdi,
    )
    cv = set_agent_auth_context(ctx)
    try:
        async def _main():
            async with open_agent_checkpointer() as checkpointer:
                graph = build_coordinator_graph(llm=llm,
                                                checkpointer=checkpointer)
                return await _run_graph(
                    graph,
                    {"user_request": REQUEST},
                    thread_id=f"coord-e2e-{uuid.uuid4().hex[:12]}",
                )

        result = asyncio.run(_main())
    except (McpClientError, AppException) as exc:
        print(f"ERROR: graph execution failed — {exc}")
        return 1
    except Exception as exc:
        # traceback.print_exception renders ExceptionGroup sub-exceptions
        # recursively (Python 3.11+). Tracebacks contain code paths and
        # exception messages only — the token lives solely in ctx.
        print("ERROR: unexpected failure — full traceback:")
        traceback.print_exception(exc)
        return 1
    finally:
        reset_agent_auth_context(cv)
        del token, ctx  # best-effort hygiene; never printed

    # --- 5. Report (no credentials, no tokens) ---
    print("=== Coordinator result ===")
    print(f"workflow_status : {result.get('workflow_status')}")
    print(f"workflow_step   : {result.get('workflow_step')}")
    print(f"detected_intent : {result.get('detected_intent')}")
    print(f"selected_agent  : {result.get('selected_agent')}")
    tools = [t.tool_name for t in result.get("tool_results") or []]
    print(f"tools invoked   : {tools or 'none'}")
    if result.get("error_info"):
        print(f"error_info      : {result['error_info']}")
    if result.get("last_tool_error"):
        print(f"last_tool_error : {result['last_tool_error']}")
    if result.get("pending_clarification_question"):
        print(f"clarification   : {result['pending_clarification_question']}")
    print(f"\nfinal_response  :\n{result.get('final_response')}")

    expected = WorkflowStatus.COMPLETED
    ok = result.get("workflow_status") == expected
    print(f"\n=== {'PASS' if ok else 'CHECK RESULT ABOVE'} ===")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
