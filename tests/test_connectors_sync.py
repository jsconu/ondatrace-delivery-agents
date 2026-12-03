import pytest

from pmo_agents.connectors.errors import (
    ConnectorCategoryMismatchError,
    ConnectorDisabledError,
    ConnectorNotFoundError,
)
from pmo_agents.connectors.sync import sync_comms_messages, sync_ppm_tasks, sync_signal_messages
from tests.fixtures.connector_fixtures import seed_org_connector
from tests.fixtures.portfolio_fixtures import seed_project


def test_sync_ppm_tasks_creates_and_updates_and_maps_status(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "fake_ppm", "ppm",
        config={
            "status_mapping": {"To Do": "not_started", "Done": "done"},
            "scripted_tasks": [
                {"external_id": "T-1", "title": "Build widget", "owner": "Jane", "status": "To Do"},
                {"external_id": "T-2", "title": "Ship widget", "owner": "Bob", "status": "In Review"},
            ],
        },
    )

    result = sync_ppm_tasks(pg_conn, org_id, connector_id)

    assert result["synced"] is True
    assert result["tasks_created"] == 2
    assert result["tasks_updated"] == 0
    assert result["unmapped_statuses"] == ["In Review"]

    rows = {r["title"]: r["status"] for r in pg_conn.execute(
        "SELECT title, status FROM tasks WHERE project_id = %s", (project_id,)
    ).fetchall()}
    assert rows["Build widget"] == "not_started"   # mapped
    assert rows["Ship widget"] == "In Review"       # unrecognized -> passed through verbatim

    unmapped_log = pg_conn.execute(
        "SELECT routing_decision FROM orchestration_log WHERE event_type = 'connector_unmapped_status'"
    ).fetchone()
    assert unmapped_log["routing_decision"]["unmapped_statuses"] == ["In Review"]

    connector_row = pg_conn.execute(
        "SELECT last_synced_at FROM org_connectors WHERE id = %s", (connector_id,)
    ).fetchone()
    assert connector_row["last_synced_at"] is not None

    # Re-sync with one task's status changed -> update, not a duplicate create.
    pg_conn.execute(
        "UPDATE org_connectors SET config = jsonb_set(config, '{scripted_tasks,0,status}', '\"Done\"') "
        "WHERE id = %s", (connector_id,),
    )
    result_2 = sync_ppm_tasks(pg_conn, org_id, connector_id)
    assert result_2["tasks_created"] == 0
    assert result_2["tasks_updated"] == 2

    count = pg_conn.execute("SELECT count(*) AS n FROM tasks WHERE project_id = %s", (project_id,)).fetchone()["n"]
    assert count == 2


def test_sync_comms_messages_dedupes_on_resync(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "fake_comms", "comms",
        config={"scripted_comms": [
            {"external_id": "M-1", "author": "Jane", "body": "Standup notes",
             "occurred_at": "2026-08-01T09:00:00"},
        ]},
    )

    result_1 = sync_comms_messages(pg_conn, org_id, connector_id)
    assert result_1["comms_created"] == 1
    assert result_1["comms_skipped_duplicate"] == 0

    result_2 = sync_comms_messages(pg_conn, org_id, connector_id)
    assert result_2["comms_created"] == 0
    assert result_2["comms_skipped_duplicate"] == 1

    count = pg_conn.execute("SELECT count(*) AS n FROM comms_log WHERE project_id = %s", (project_id,)).fetchone()["n"]
    assert count == 1


def test_sync_ppm_and_comms_via_real_mcp_server(pg_conn, org_id):
    """End-to-end through real MCP subprocesses (Phase 45) -- real subprocess spawn, real MCP
    handshake, real tool call, JSON parse, field map, DB upsert, with zero mocking anywhere."""
    import sys

    project_id = seed_project(pg_conn, org_id, "P1")
    demo_config = {"command": sys.executable, "args": ["-m", "pmo_agents.connectors.demo_mcp_server"]}

    ppm_connector_id = seed_org_connector(pg_conn, org_id, project_id, "mcp_ppm", "ppm", config=demo_config)
    ppm_result = sync_ppm_tasks(pg_conn, org_id, ppm_connector_id)
    assert ppm_result["synced"] is True
    assert ppm_result["tasks_created"] == 2
    titles = {r["title"] for r in pg_conn.execute(
        "SELECT title FROM tasks WHERE project_id = %s", (project_id,)
    ).fetchall()}
    assert titles == {"Wire up the demo", "Write the docs"}

    comms_connector_id = seed_org_connector(pg_conn, org_id, project_id, "mcp_comms", "comms", config=demo_config)
    comms_result = sync_comms_messages(pg_conn, org_id, comms_connector_id)
    assert comms_result["synced"] is True
    assert comms_result["comms_created"] == 1
    body = pg_conn.execute(
        "SELECT body FROM comms_log WHERE project_id = %s", (project_id,)
    ).fetchone()["body"]
    assert body == "Kicking this off."


def test_sync_comms_messages_via_slack_comms_connector(pg_conn, org_id, monkeypatch):
    """Real registry path (connector_type="slack_comms") -- registry.get_connector never passes a
    slack_client kwarg, so SlackCommsConnector would otherwise construct a real RealSlackClient()
    internally. Monkeypatching the class reference at the module level intercepts that
    construction without touching CONNECTOR_FACTORIES' fixed 2-arg factory type (Phase 50's own
    flagged test-coverage seam)."""
    from pmo_agents.connectors import slack_adapter
    from tests.fixtures.slack_fixtures import FakeSlackClient

    fake = FakeSlackClient()
    fake.scripted_messages = [{"type": "message", "ts": "1700000000.000100", "user": "U1", "text": "hello"}]
    monkeypatch.setattr(slack_adapter, "RealSlackClient", lambda: fake)

    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        config={"channel_id": "C1"}, credentials={"bot_token": "xoxb-fake"},
    )

    result = sync_comms_messages(pg_conn, org_id, connector_id)
    assert result["synced"] is True
    assert result["comms_created"] == 1
    body = pg_conn.execute("SELECT body FROM comms_log WHERE project_id = %s", (project_id,)).fetchone()["body"]
    assert body == "hello"


def test_sync_signal_messages_creates_inbox_messages_org_level(pg_conn, org_id):
    connector_id = seed_org_connector(
        pg_conn, org_id, None, "fake_comms", "signal",
        config={
            "scripted_comms": [
                {"external_id": "M-1", "author": "alice", "body": "We should build a new intranet",
                 "occurred_at": "2026-09-01T12:00:00"},
            ],
        },
    )

    result = sync_signal_messages(pg_conn, org_id, connector_id)
    assert result["synced"] is True
    assert result["messages_created"] == 1
    assert result["messages_skipped_duplicate"] == 0

    row = pg_conn.execute(
        "SELECT source, author, body FROM inbox_messages WHERE org_id = %s", (org_id,)
    ).fetchone()
    assert row["source"] == "fake_comms"
    assert row["author"] == "alice"
    assert row["body"] == "We should build a new intranet"

    # a resync doesn't duplicate
    result2 = sync_signal_messages(pg_conn, org_id, connector_id)
    assert result2["messages_created"] == 0
    assert result2["messages_skipped_duplicate"] == 1

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s", (org_id,)
    ).fetchone()["n"]
    assert count == 1


def test_sync_signal_messages_fail_closed_category_mismatch(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    comms_id = seed_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms")

    with pytest.raises(ConnectorCategoryMismatchError):
        sync_signal_messages(pg_conn, org_id, comms_id)


def test_sync_ppm_tasks_fail_closed_paths(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    disabled_id = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm", enabled=False)
    comms_id = seed_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms")

    with pytest.raises(ConnectorNotFoundError):
        sync_ppm_tasks(pg_conn, org_id, "00000000-0000-0000-0000-000000000000")

    with pytest.raises(ConnectorDisabledError):
        sync_ppm_tasks(pg_conn, org_id, disabled_id)

    with pytest.raises(ConnectorCategoryMismatchError):
        sync_ppm_tasks(pg_conn, org_id, comms_id)


def test_a_full_snapshot_labels_tasks_gone_from_the_source_and_status_and_risk_leave_them_out(pg_conn, org_id, monkeypatch):
    from pmo_agents.connectors import sync as sync_module
    from pmo_agents.risk_agent.tools import fetch_tasks as risk_tasks
    from pmo_agents.status_agent.tools import fetch_tasks as status_tasks

    real = sync_module.get_connector

    def snapshot_connector(*args, **kwargs):
        adapter = real(*args, **kwargs)
        adapter.full_snapshot = True
        return adapter

    monkeypatch.setattr(sync_module, "get_connector", snapshot_connector)
    project_id = seed_project(pg_conn, org_id, "P1")
    tasks = [{"external_id": k, "title": k, "status": "To Do"} for k in ("PLAT-1", "PLAT-2")]
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm", config={"scripted_tasks": tasks})

    def set_snapshot(items):
        pg_conn.execute("UPDATE org_connectors SET config = jsonb_set(config, '{scripted_tasks}', %s::jsonb) WHERE id = %s",
                        (__import__("json").dumps(items), connector_id))

    def missing():
        return {r["external_id"] for r in pg_conn.execute(
            "SELECT external_id FROM tasks WHERE project_id = %s AND missing_from_source_at IS NOT NULL", (project_id,))}

    assert sync_ppm_tasks(pg_conn, org_id, connector_id)["tasks_missing"] == 0

    set_snapshot(tasks[:1])  # PLAT-2 deleted or moved in Jira
    assert sync_ppm_tasks(pg_conn, org_id, connector_id)["tasks_missing"] == 1
    assert missing() == {"PLAT-2"}
    assert {t["title"] for t in risk_tasks(pg_conn, project_id)} == {"PLAT-1"}
    assert {t["title"] for t in status_tasks(pg_conn, project_id)} == {"PLAT-1"}

    set_snapshot([])  # nothing at all: more likely lost access than a deleted project, so nothing new is marked
    sync_ppm_tasks(pg_conn, org_id, connector_id)
    assert missing() == {"PLAT-2"}

    set_snapshot(tasks)  # it came back
    assert sync_ppm_tasks(pg_conn, org_id, connector_id)["tasks_missing"] == 0 and missing() == set()
