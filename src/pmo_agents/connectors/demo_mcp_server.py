"""A tiny, real MCP server -- list_tasks/list_comments/send_message tools over a fixed, hardcoded
demo dataset. This is what mcp_adapter.py's McpPPMConnector/McpCommsConnector prove themselves
against with zero external credentials or network calls: a real subprocess speaking the real MCP
stdio protocol, not a mocked object -- the same "prove the abstraction against something real"
instinct fake_adapter.py's own docstring describes, just against an actual protocol boundary this
time rather than an in-process fake.

Every tool returns a plain JSON-encoded string (never a bare list/dict) -- confirmed directly
against the installed `mcp` SDK that a bare-list/dict return auto-splits into one TextContent
block per item (or omits structured_content entirely for a bare dict), neither of which round-trips
reliably through a single json.loads() call. An explicit `-> str` returning `json.dumps(...)`
always produces exactly one TextContent block whose `.text` is exactly what was returned.

Field names in the demo dataset already match ExternalTask/ExternalComm/SendResult's own field
names verbatim, so mcp_adapter.py's default (empty) field_map works against this server with zero
configuration -- see mcp_adapter.py for how a real, differently-shaped server would be remapped.

Run directly for a hands-on demo: `python -m pmo_agents.connectors.demo_mcp_server`.
"""

from __future__ import annotations

import json

from mcp.server import MCPServer

mcp = MCPServer("pmo-agents-demo")

_DEMO_TASKS = [
    {"external_id": "DEMO-1", "title": "Wire up the demo", "owner": "Ada", "status": "in_progress"},
    {"external_id": "DEMO-2", "title": "Write the docs", "owner": None, "status": "not_started"},
]
_DEMO_COMMENTS = [
    {
        "external_id": "C-1", "author": "Ada", "body": "Kicking this off.",
        "occurred_at": "2026-09-05T09:00:00",
    },
]
_sent_messages: list[dict] = []


@mcp.tool()
def list_tasks(since: str | None = None) -> str:
    """List demo tasks. Args: since: optional ISO timestamp, ignored by this fixed demo dataset."""
    return json.dumps(_DEMO_TASKS)


@mcp.tool()
def list_comments(since: str | None = None) -> str:
    """List demo comments. Args: since: optional ISO timestamp, ignored by this fixed demo dataset."""
    return json.dumps(_DEMO_COMMENTS)


@mcp.tool()
def send_message(channel: str, text: str) -> str:
    """Record a demo message send. Args: channel: destination channel name. text: message body."""
    _sent_messages.append({"channel": channel, "text": text})
    return json.dumps({"message_id": f"demo-msg-{len(_sent_messages)}", "status": "sent"})


if __name__ == "__main__":
    mcp.run(transport="stdio")
