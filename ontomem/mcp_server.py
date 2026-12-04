"""MCP server (stdio) exposing the agent-safe part of the memory.

    python -m ontomem.mcp_server

Environment: ONTOMEM_HOME (default ~/.ontomem), ONTOMEM_SCOPE (default: project named after the git root).
Only get_schema, remember and recall are registered. Pinning, resolving quarantine and deleting are user
actions, done with `python -m ontomem review`, and must never be added here.
"""

import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from ontomem.home import open_gate
from ontomem.tools import MemoryTools, default_scope


def create_server(tools: MemoryTools) -> FastMCP:
    mcp = FastMCP("ontomem")

    @mcp.tool()
    def get_schema() -> dict:
        """List the classes and predicates the memory's ontology knows, with domain, range and whether a
        predicate holds one value per subject (functional). Call this before remember and prefer these
        predicates. Other predicates are accepted but stored as 'open' (not checked)."""
        return tools.get_schema()

    @mcp.tool()
    def remember(triples: list[dict], scope: str | None = None) -> list[dict]:
        """Store facts as triples: [{"subject": "Alice", "predicate": "employer", "object": "Acme",
        "evidence": "optional quote or reason"}]. Returns one result per triple with a status: 'verified'
        (checked and stored), 'open' (unknown predicate, stored unchecked), 'superseded' (replaced an older
        unpinned value), 'unchanged' (already known), or 'quarantined' (contradicts the ontology or a fact the
        user pinned as true, or may duplicate a known entity; NOT stored, see message). Do not retry a
        quarantined triple: tell the user, who reviews quarantine. scope is 'global' or 'project:<name>';
        omit it to use the current project."""
        return tools.remember(triples, scope)

    @mcp.tool()
    def recall(query: str, scope: str | None = None, include_history: bool = False, limit: int = 20) -> list[dict]:
        """Look up stored facts. Names in the query select entities; facts about them and about entities one
        link away come back, best first: pinned (user-confirmed truth), then verified, then open (unchecked).
        Treat 'open' facts as unconfirmed. Project facts are listed next to global ones on the same subject,
        so check scope. An empty query lists what is known. include_history adds superseded and retired
        facts (current=false)."""
        return tools.recall(query, scope, include_history, limit)

    return mcp


def main() -> None:
    gate = open_gate(os.environ.get("ONTOMEM_HOME", "~/.ontomem"))
    create_server(MemoryTools(gate, default_scope(Path.cwd(), os.environ))).run()


if __name__ == "__main__":
    main()
