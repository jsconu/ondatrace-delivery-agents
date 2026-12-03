"""Real subprocess round-trips against the demo MCP server -- no mocking, no network, no
credentials, so these run in the default offline pytest invocation with no `live` marker.
"""

import json
import sys

import pytest

from pmo_agents.connectors.mcp_client import McpToolError, call_mcp_tool_sync

_DEMO_SERVER_ARGS = [sys.executable, "-m", "pmo_agents.connectors.demo_mcp_server"]


def _call(tool_name: str, tool_args: dict) -> str:
    return call_mcp_tool_sync(_DEMO_SERVER_ARGS[0], _DEMO_SERVER_ARGS[1:], tool_name, tool_args)


def test_list_tasks_returns_real_demo_dataset():
    text = _call("list_tasks", {"since": None})
    tasks = json.loads(text)
    assert tasks == [
        {"external_id": "DEMO-1", "title": "Wire up the demo", "owner": "Ada", "status": "in_progress"},
        {"external_id": "DEMO-2", "title": "Write the docs", "owner": None, "status": "not_started"},
    ]


def test_list_comments_returns_real_demo_dataset():
    text = _call("list_comments", {"since": None})
    comments = json.loads(text)
    assert comments == [
        {"external_id": "C-1", "author": "Ada", "body": "Kicking this off.",
         "occurred_at": "2026-09-05T09:00:00"},
    ]


def test_send_message_records_and_returns_a_real_id():
    text = _call("send_message", {"channel": "#demo", "text": "hello"})
    result = json.loads(text)
    assert result["status"] == "sent"
    assert result["message_id"].startswith("demo-msg-")


def test_unknown_tool_name_raises_mcp_tool_error():
    with pytest.raises(McpToolError):
        _call("does_not_exist", {})
