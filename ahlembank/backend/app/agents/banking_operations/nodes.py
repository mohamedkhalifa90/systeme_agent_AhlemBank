"""LangGraph node wiring for the Banking Operations Agent (Phase 6.5).

Same factory pattern as Account Intelligence: injectable agent for tests,
settings-built production agent otherwise.
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents.banking_operations.agent import BankingOperationsAgent
from app.agents.mcp_adapter import AgentMcpToolAdapter
from app.agents.state import BankingState


def default_agent() -> BankingOperationsAgent:
    """Build the production agent from application settings."""
    from app.agents.llm import GroqLLMClient
    from app.mcp.client import BankingMcpClient

    return BankingOperationsAgent(
        llm=GroqLLMClient.from_settings(),
        adapter=AgentMcpToolAdapter(BankingMcpClient.from_settings()),
    )


def banking_operations_node(
    agent: BankingOperationsAgent | None = None,
):
    """Return an async LangGraph node running the Banking Operations agent."""
    resolved = agent or default_agent()

    async def node(state: BankingState) -> dict[str, Any]:
        return await resolved.run(state)

    return node


def build_banking_operations_graph(
    agent: BankingOperationsAgent | None = None,
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """Compile a standalone subgraph: START → banking_operations → END."""
    if checkpointer is None:
        from langgraph.checkpoint.memory import MemorySaver

        checkpointer = MemorySaver()

    graph = StateGraph(BankingState)
    graph.add_node("banking_operations", banking_operations_node(agent))
    graph.set_entry_point("banking_operations")
    graph.add_edge("banking_operations", END)
    return graph.compile(checkpointer=checkpointer)
