"""The MCP protocol surface: which tools an agent can see, and that the wiring reaches the memory."""

import asyncio
import json

from ontomem.mcp_server import create_server
from ontomem.tools import MemoryTools


def server_for(gate):
    return create_server(MemoryTools(gate, "global"))


def test_only_agent_safe_tools_are_registered(gate):
    tools = asyncio.run(server_for(gate).list_tools())

    # Pinning, resolving quarantine, retiring and purging belong to the user's CLI, never to the agent.
    assert {t.name for t in tools} == {"get_schema", "remember", "recall"}
    assert all(t.description for t in tools)


def test_a_call_through_the_server_reaches_the_memory(gate):
    server = server_for(gate)
    triple = {"subject": "Alice", "predicate": "employer", "object": "Acme"}

    asyncio.run(server.call_tool("remember", {"triples": [triple]}))
    content, _ = asyncio.run(server.call_tool("recall", {"query": "Alice"}))

    recalled = [json.loads(block.text) for block in content]
    assert [(f["subject"], f["predicate"], f["object"], f["tier"]) for f in recalled] == [
        ("Alice", "employer", "Acme", "verified")
    ]
