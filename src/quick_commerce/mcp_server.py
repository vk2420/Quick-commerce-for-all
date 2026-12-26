"""MCP server: exposes the quick commerce tools to Claude or any MCP client.

Start it with `qcom mcp` or `qcom-mcp` (stdio). Tools return numbers computed by
the engines, and the assistant is told to explain or challenge a number, never to
invent one. `check_answer` compares a draft answer with the recorded tool results.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .answer_check import Ledger
from .pack import pack

CHECK_INSTRUCTIONS = (
    "[answer check] Before you send an answer that contains numbers, dates or ids from these tools, pass the "
    "full draft to check_answer. If ok is false, fix what it lists and check again. Never send a value it "
    "lists as unsupported or misplaced."
)


def build_server() -> MCPServer:
    p = pack()
    server = MCPServer(name="quick-commerce-agents", instructions=f"{CHECK_INSTRUCTIONS}\n\n{p.instructions}")
    ledger = Ledger()
    for fn in p.tools:
        server.tool()(ledger.wrap(fn))

    def check_answer(answer: str) -> dict:
        """Check a draft answer before sending it: finds numbers, dates and ids that no tool returned in this
        session, or that belong to a different SKU or store than the one named."""
        return ledger.check(answer)

    server.tool()(check_answer)
    return server


server = build_server()


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
