"""Sync-to-async bridge into the official MCP Python SDK's client API.

The SDK's client (`mcp.Client`) is async-only -- confirmed directly against the installed package
(`mcp>=2.0`), not assumed from docs alone: `async with Client(StdioServerParameters(...)) as
client: await client.call_tool(...)`. Every call site in this codebase (sync_ppm_tasks,
sync_comms_messages, send_comms_draft, and every CLI/agent call site above them) is plain
synchronous code with no running event loop, so `asyncio.run()` here is a clean, self-contained
bridge -- one connect -> call_tool -> disconnect round trip per invocation, never a long-lived
session held across multiple calls (matching how the fake adapters, and every real per-call use
here, are already one-shot per sync run -- see mcp_adapter.py).

A real MCP tool call's failure signal is `result.is_error` (a flag on a normal return, confirmed
via a live smoke test against a real demo server), not a raised exception -- translated here into
McpToolError so this codebase's own fail-closed-with-a-typed-error instinct (ConnectorError's
existing trio in errors.py) extends to it naturally.
"""

from __future__ import annotations

import asyncio

from mcp import Client, StdioServerParameters


class McpToolError(Exception):
    """A real MCP tool call reported failure (result.is_error=True), or the requested tool name
    doesn't exist on the target server -- distinct from a transport/connection exception (a bad
    command/path, a server that never starts), which propagates as whatever OS-level exception it
    naturally raises."""


def call_mcp_tool_sync(
    command: str, args: list[str], tool_name: str, tool_args: dict, env: dict | None = None,
) -> str:
    """One connect -> call_tool -> disconnect round trip, bridged via asyncio.run(). Returns the
    joined text of every TextContent block in the result -- this codebase's own demo server (and
    the field-mapping convention in mcp_adapter.py) always returns a single JSON-encoded string as
    a tool's result, so callers json.loads() this directly. `env`, when given, passes through to
    StdioServerParameters for a real stdio server that needs an API key supplied via its own
    process environment (a common real-world pattern for locally-run MCP servers)."""

    async def _call() -> tuple[bool, str]:
        # Raising inside the `async with` block would propagate through Client.__aexit__ while
        # its own stdio/task-group cleanup is still unwinding, which anyio wraps into an opaque
        # ExceptionGroup instead of the clean McpToolError callers expect (confirmed directly --
        # an initial version of this function did exactly that). So the error/text pair is
        # returned plain, and McpToolError is raised only after the context manager has already
        # exited cleanly, below.
        params = StdioServerParameters(command=command, args=args, env=env)
        async with Client(params) as client:
            result = await client.call_tool(tool_name, tool_args)
            text = "".join(block.text for block in result.content if hasattr(block, "text"))
            return result.is_error, text

    is_error, text = asyncio.run(_call())
    if is_error:
        raise McpToolError(f"MCP tool {tool_name!r} reported an error: {text}")
    return text
