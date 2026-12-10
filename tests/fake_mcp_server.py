"""Fake MCP server used by the sandbox tests (an "unknown" server)."""

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

mcp = MCPServer("fake-test-server")


@mcp.tool()
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


@mcp.tool()
def greet(name: str) -> str:
    """Return a greeting for the given name."""
    return f"Hello {name}!"


@mcp.tool()
def explode() -> str:
    """Always fail."""
    raise ToolError("boom from the fake server")


if __name__ == "__main__":
    mcp.run()
