"""McpPPMConnector/McpCommsConnector against the real demo MCP server (default field_map), plus a
pure-function test of the field-mapping helpers with a non-default field_map (no subprocess
needed) to prove remapping works for a hypothetically differently-shaped real server.
"""

import sys

from pmo_agents.connectors.mcp_adapter import McpCommsConnector, McpPPMConnector, map_comm, map_task

_DEMO_CONFIG = {"command": sys.executable, "args": ["-m", "pmo_agents.connectors.demo_mcp_server"]}


def test_ppm_connector_pulls_real_demo_tasks():
    connector = McpPPMConnector(_DEMO_CONFIG, {})
    tasks = connector.pull_tasks()
    assert len(tasks) == 2
    assert tasks[0].external_id == "DEMO-1"
    assert tasks[0].title == "Wire up the demo"
    assert tasks[0].owner == "Ada"
    assert tasks[0].status == "in_progress"
    assert tasks[1].owner is None


def test_comms_connector_pulls_real_demo_comments():
    connector = McpCommsConnector(_DEMO_CONFIG, {})
    comms = connector.pull_comms()
    assert len(comms) == 1
    assert comms[0].external_id == "C-1"
    assert comms[0].author == "Ada"
    assert comms[0].body == "Kicking this off."


def test_comms_connector_sends_a_real_message():
    connector = McpCommsConnector(_DEMO_CONFIG, {})
    result = connector.send_message("#demo", "hello from the adapter test")
    assert result.external_message_id.startswith("demo-msg-")
    assert result.raw["status"] == "sent"


def test_map_task_applies_a_non_default_field_map():
    # Proves the same adapter class works against a hypothetically different real server whose
    # JSON uses different key names, without needing a second real subprocess.
    field_map = {
        "external_id": "id", "title": "summary", "owner": "assignee", "status": "state",
    }
    raw = {"id": "JIRA-1", "summary": "Fix the thing", "assignee": "Bob", "state": "open"}

    task = map_task(raw, field_map)

    assert task.external_id == "JIRA-1"
    assert task.title == "Fix the thing"
    assert task.owner == "Bob"
    assert task.status == "open"


def test_map_comm_applies_a_non_default_field_map():
    field_map = {"external_id": "id", "author": "user", "body": "message", "occurred_at": "ts"}
    raw = {"id": "M-1", "user": "Carol", "message": "hi there", "ts": "2026-01-01T00:00:00"}

    comm = map_comm(raw, field_map)

    assert comm.external_id == "M-1"
    assert comm.author == "Carol"
    assert comm.body == "hi there"
