"""LangGraph node wiring for the Account Intelligence Agent (Phase 6.4).

The agent is exposed as an async node factory so tests and the future
Coordinator can inject fakes; production builds from settings lazily.
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents.account_intelligence.agent import AccountIntelligenceAgent
from app.agents.mcp_adapter import AgentMcpToolAdapter
from app.agents.state import BankingState


def default_agent() -> AccountIntelligenceAgent:
    """Build the production agent from application settings."""
    from app.agents.llm import GroqLLMClient
    from app.mcp.client import BankingMcpClient

    return AccountIntelligenceAgent(
        llm=GroqLLMClient.from_settings(),
        adapter=AgentMcpToolAdapter(BankingMcpClient.from_settings()),
    )


def account_intelligence_node(
    agent: AccountIntelligenceAgent | None = None,
):
    """Return an async LangGraph node running the Account Intelligence agent.

    ``agent`` may be injected (tests/fakes); when None a production agent is
    built from settings at graph-construction time.
    """
    resolved = agent or default_agent()

    async def node(state: BankingState) -> dict[str, Any]:
        return await resolved.run(state)

    return node


def build_account_intelligence_graph(
    agent: AccountIntelligenceAgent | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """Compile a standalone subgraph: START → account_intelligence → END.

    The Phase 6.1 Coordinator will embed this as a node/subgraph later;
    until then it runs independently for tests and direct invocation.
    """
    if checkpointer is None:
        from langgraph.checkpoint.memory import MemorySaver

        checkpointer = MemorySaver()

    graph = StateGraph(BankingState)
    graph.add_node("account_intelligence", account_intelligence_node(agent))
    graph.set_entry_point("account_intelligence")
    graph.add_edge("account_intelligence", END)
    return graph.compile(checkpointer=checkpointer)
