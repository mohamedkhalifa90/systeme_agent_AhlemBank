"""MCPServer instance shared by tools and the HTTP entrypoint (mcp 2.x API)."""

from mcp.server.mcpserver import MCPServer

mcp = MCPServer("AhlemBank Banking MCP")
