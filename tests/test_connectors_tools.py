from datetime import date, datetime

import pytest

from pmo_agents.connectors import tools
from pmo_agents.connectors.base import ExternalComm, ExternalTask
from pmo_agents.connectors.errors import (
    ConnectorCategoryMismatchError,
    ConnectorDisabledError,
    ConnectorNotFoundError,
)
from tests.fixtures.comms_fixtures import seed_comms_draft
from tests.fixtures.connector_fixtures import seed_org_connector
from tests.fixtures.portfolio_fixtures import seed_project


def test_upsert_task_from_external_creates_then_updates_same_identity(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm")

    task = ExternalTask(external_id="T-1", title="Build widget", owner="Jane", status="in_progress")
    task_id_1, was_created_1 = tools.upsert_task_from_external(pg_conn, project_id, connector_id, task, "in_progress")
    assert was_created_1 is True

    updated_task = ExternalTask(external_id="T-1", title="Build widget v2", owner="Bob", status="done")
    task_id_2, was_created_2 = tools.upsert_task_from_external(pg_conn, project_id, connector_id, updated_task, "done")
    assert was_created_2 is False
    assert task_id_2 == task_id_1

    row = pg_conn.execute("SELECT title, owner, status FROM tasks WHERE id = %s", (task_id_1,)).fetchone()
    assert row["title"] == "Build widget v2"  # last-write-wins, proven not just asserted
    assert row["owner"] == "Bob"
    assert row["status"] == "done"

    count = pg_conn.execute("SELECT count(*) AS n FROM tasks WHERE project_id = %s", (project_id,)).fetchone()["n"]
    assert count == 1


def test_upsert_comm_from_external_is_no_op_on_duplicate(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms")

    comm = ExternalComm(external_id="M-1", author="Jane", body="hello", occurred_at=datetime(2026, 8, 1, 9, 0))
    first_id = tools.upsert_comm_from_external(pg_conn, project_id, connector_id, "fake_comms", comm)
    assert first_id is not None

    second_id = tools.upsert_comm_from_external(pg_conn, project_id, connector_id, "fake_comms", comm)
    assert second_id is None  # duplicate-skipped

    count = pg_conn.execute("SELECT count(*) AS n FROM comms_log WHERE project_id = %s", (project_id,)).fetchone()["n"]
    assert count == 1


def test_fetch_enabled_connector_fail_closed_paths(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    disabled_id = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm", enabled=False)
    ppm_id = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm")

    with pytest.raises(ConnectorNotFoundError):
        tools.fetch_enabled_connector(pg_conn, org_id, "00000000-0000-0000-0000-000000000000", "ppm")

    with pytest.raises(ConnectorDisabledError):
        tools.fetch_enabled_connector(pg_conn, org_id, disabled_id, "ppm")

    with pytest.raises(ConnectorCategoryMismatchError):
        tools.fetch_enabled_connector(pg_conn, org_id, ppm_id, "comms")


def test_mark_draft_approved_is_idempotent_and_validates_org(pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id)

    result_1 = tools.mark_draft_approved(pg_conn, org_id, draft_id, approved_by="alice")
    assert result_1 == {"approved": True, "already_approved": False}

    result_2 = tools.mark_draft_approved(pg_conn, org_id, draft_id, approved_by="alice")
    assert result_2 == {"approved": True, "already_approved": True}

    row = pg_conn.execute(
        "SELECT approval_status, approved_by FROM comms_drafts WHERE id = %s", (draft_id,)
    ).fetchone()
    assert row["approval_status"] == "approved"
    assert row["approved_by"] == "alice"


def test_mark_draft_approved_rejects_wrong_org(pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    draft_id = seed_comms_draft(pg_conn, org_id=other_org_id)

    with pytest.raises(ValueError):
        tools.mark_draft_approved(pg_conn, org_id, draft_id)


def test_mark_draft_approved_refuses_an_already_rejected_draft(pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id)
    tools.reject_draft(pg_conn, org_id, draft_id)

    with pytest.raises(ValueError):
        tools.mark_draft_approved(pg_conn, org_id, draft_id)


def test_reject_draft_is_idempotent_and_validates_org(pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id)

    result_1 = tools.reject_draft(pg_conn, org_id, draft_id, reason="not accurate")
    assert result_1 == {"rejected": True, "already_rejected": False}

    result_2 = tools.reject_draft(pg_conn, org_id, draft_id, reason="not accurate")
    assert result_2 == {"rejected": True, "already_rejected": True}

    row = pg_conn.execute(
        "SELECT approval_status, rejected_reason FROM comms_drafts WHERE id = %s", (draft_id,)
    ).fetchone()
    assert row["approval_status"] == "rejected"
    assert row["rejected_reason"] == "not accurate"


def test_reject_draft_refuses_an_already_approved_draft(pg_conn, org_id):
    draft_id = seed_comms_draft(pg_conn, org_id=org_id)
    tools.mark_draft_approved(pg_conn, org_id, draft_id)

    with pytest.raises(ValueError):
        tools.reject_draft(pg_conn, org_id, draft_id)

    row = pg_conn.execute("SELECT approval_status FROM comms_drafts WHERE id = %s", (draft_id,)).fetchone()
    assert row["approval_status"] == "approved"  # never silently flipped


def test_list_org_connectors_filters_by_category(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    ppm_id = seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm")
    comms_id = seed_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms")

    all_connectors = tools.list_org_connectors(pg_conn, org_id)
    assert {str(c["id"]) for c in all_connectors} == {ppm_id, comms_id}

    comms_only = tools.list_org_connectors(pg_conn, org_id, category="comms")
    assert {str(c["id"]) for c in comms_only} == {comms_id}


def test_list_deliveries_for_draft_orders_most_recent_first(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms")
    draft_id = seed_comms_draft(pg_conn, org_id=org_id)

    first_id = tools.insert_delivery_record(pg_conn, draft_id, connector_id, "fake_comms", "#a", "sent")
    second_id = tools.insert_delivery_record(pg_conn, draft_id, connector_id, "fake_comms", "#b", "failed", error_detail="boom")

    # now() is frozen for the whole test transaction, so both inserts would otherwise share the
    # exact same sent_at -- control ordering explicitly via UPDATE, same technique this project's
    # other tests use when a DB-frozen clock would make simultaneous inserts indistinguishable.
    pg_conn.execute("UPDATE comms_deliveries SET sent_at = now() - interval '1 minute' WHERE id = %s", (first_id,))

    deliveries = tools.list_deliveries_for_draft(pg_conn, draft_id)
    assert [str(d["id"]) for d in deliveries] == [second_id, first_id]


# --- Phase 50: Slack connector setup helpers ------------------------------------------------

def test_fetch_connector_row_returns_a_disabled_connector_with_no_gate(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "slack_comms", "comms", enabled=False)

    row = tools.fetch_connector_row(pg_conn, org_id, connector_id)
    assert row is not None
    assert row["enabled"] is False


def test_fetch_connector_row_returns_none_for_wrong_org(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "slack_comms", "comms", enabled=False)

    row = tools.fetch_connector_row(pg_conn, "00000000-0000-0000-0000-000000000000", connector_id)
    assert row is None


def test_set_connector_config_and_enable_writes_config_and_flips_enabled(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "slack_comms", "comms", enabled=False)

    tools.set_connector_config_and_enable(pg_conn, connector_id, {"channel_id": "C1", "channel_name": "general"})

    row = tools.fetch_connector_row(pg_conn, org_id, connector_id)
    assert row["enabled"] is True
    assert row["config"] == {"channel_id": "C1", "channel_name": "general"}


def test_delete_org_connector_removes_the_row_and_returns_true(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "slack_comms", "comms")

    assert tools.delete_org_connector(pg_conn, org_id, project_id, connector_id) is True
    assert tools.fetch_connector_row(pg_conn, org_id, connector_id) is None


def test_delete_org_connector_returns_false_for_a_nonexistent_row(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    assert tools.delete_org_connector(pg_conn, org_id, project_id, "00000000-0000-0000-0000-000000000000") is False


def test_list_connectors_for_project_is_project_filtered(pg_conn, org_id):
    project_a = seed_project(pg_conn, org_id, "Project A")
    project_b = seed_project(pg_conn, org_id, "Project B")
    connector_a = seed_org_connector(pg_conn, org_id, project_a, "slack_comms", "comms")
    seed_org_connector(pg_conn, org_id, project_b, "slack_comms", "comms")

    connectors = tools.list_connectors_for_project(pg_conn, org_id, project_a)
    assert [str(c["id"]) for c in connectors] == [connector_a]


def test_create_org_connector_accepts_null_project_id_for_signal_category(pg_conn, org_id):
    connector_id = seed_org_connector(pg_conn, org_id, None, "slack_signal", "signal")
    row = tools.fetch_connector_row(pg_conn, org_id, connector_id)
    assert row["project_id"] is None
    assert row["category"] == "signal"


def test_delete_org_level_connector_removes_the_row_and_returns_true(pg_conn, org_id):
    connector_id = seed_org_connector(pg_conn, org_id, None, "slack_signal", "signal")

    assert tools.delete_org_level_connector(pg_conn, org_id, connector_id) is True
    assert tools.fetch_connector_row(pg_conn, org_id, connector_id) is None


def test_delete_org_level_connector_never_matches_a_project_scoped_row(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "slack_comms", "comms")

    assert tools.delete_org_level_connector(pg_conn, org_id, connector_id) is False
    assert tools.fetch_connector_row(pg_conn, org_id, connector_id) is not None


def test_delete_org_connector_never_matches_an_org_level_row(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, None, "slack_signal", "signal")

    assert tools.delete_org_connector(pg_conn, org_id, project_id, connector_id) is False
    assert tools.fetch_connector_row(pg_conn, org_id, connector_id) is not None


def test_insert_inbox_message_from_external_creates_then_skips_duplicate(pg_conn, org_id):
    connector_id = seed_org_connector(pg_conn, org_id, None, "slack_signal", "signal")
    comm = ExternalComm(external_id="M-1", author="U1", body="We need a new intranet",
                         occurred_at=datetime(2026, 9, 1, 12, 0))

    message_id = tools.insert_inbox_message_from_external(pg_conn, org_id, connector_id, "slack_signal", comm)
    assert message_id is not None

    duplicate_id = tools.insert_inbox_message_from_external(pg_conn, org_id, connector_id, "slack_signal", comm)
    assert duplicate_id is None

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s", (org_id,)
    ).fetchone()["n"]
    assert count == 1

    row = pg_conn.execute("SELECT source, author, body FROM inbox_messages WHERE id = %s", (message_id,)).fetchone()
    assert row["source"] == "slack_signal"
    assert row["author"] == "U1"
    assert row["body"] == "We need a new intranet"


# --- Phase D: event-triggered syncs -------------------------------------------------------------

def _pending_rows(conn):
    return conn.execute("SELECT org_connector_id FROM pending_connector_syncs").fetchall()


def test_marking_pending_is_idempotent_across_repeated_events(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "slack_comms", "comms")

    tools.mark_connector_sync_pending(pg_conn, connector_id)
    tools.mark_connector_sync_pending(pg_conn, connector_id)

    rows = _pending_rows(pg_conn)
    assert [str(r["org_connector_id"]) for r in rows] == [connector_id]  # one row, not two


def test_clearing_pending_removes_the_row_and_is_a_safe_no_op_on_a_connector_never_marked(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(pg_conn, org_id, project_id, "slack_comms", "comms")
    tools.mark_connector_sync_pending(pg_conn, connector_id)

    tools.clear_connector_sync_pending(pg_conn, connector_id)
    tools.clear_connector_sync_pending(pg_conn, connector_id)  # a second clear is a no-op, not an error

    assert _pending_rows(pg_conn) == []


def test_resolve_slack_connectors_for_event_matches_team_and_channel(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        config={"channel_id": "C123", "channel_name": "general"},
        credentials={"bot_token": "xoxb-1", "team_id": "T999"},
    )

    matches = tools.resolve_slack_connectors_for_event(pg_conn, "T999", "C123")

    assert [m["id"] for m in matches] == [connector_id]
    assert matches[0]["category"] == "comms"


def test_resolve_slack_connectors_for_event_requires_both_team_and_channel_to_match(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    seed_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        config={"channel_id": "C123"}, credentials={"bot_token": "xoxb-1", "team_id": "T999"},
    )

    assert tools.resolve_slack_connectors_for_event(pg_conn, "T999", "C_OTHER") == []  # right team, wrong channel
    assert tools.resolve_slack_connectors_for_event(pg_conn, "T_OTHER", "C123") == []  # right channel, wrong team


def test_resolve_slack_connectors_for_event_ignores_a_disabled_connector(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    seed_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        config={"channel_id": "C123"}, credentials={"bot_token": "xoxb-1", "team_id": "T999"}, enabled=False,
    )

    assert tools.resolve_slack_connectors_for_event(pg_conn, "T999", "C123") == []


def test_resolve_slack_connectors_for_event_ignores_a_non_slack_connector(pg_conn, org_id):
    """A PPM connector's config/credentials have a completely different shape (never encrypted
    the same way, never a team_id/channel_id) -- this must never be matched against a Slack event."""
    project_id = seed_project(pg_conn, org_id, "P1")
    seed_org_connector(pg_conn, org_id, project_id, "fake_ppm", "ppm")

    assert tools.resolve_slack_connectors_for_event(pg_conn, "T999", "C123") == []


def test_resolve_slack_connectors_for_event_returns_every_match_across_orgs(pg_conn, org_id):
    """A real Slack workspace/channel could in principle be connected from more than one local
    org -- every match is returned, not just the first."""
    other_org = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()["id"]
    p1 = seed_project(pg_conn, org_id, "P1")
    c1 = seed_org_connector(
        pg_conn, org_id, p1, "slack_comms", "comms",
        config={"channel_id": "C123"}, credentials={"bot_token": "xoxb-1", "team_id": "T999"},
    )
    # slack_signal is an org-level connector -- project_id must be NULL (org_connectors' own
    # category/project_id CHECK constraint), unlike slack_comms above.
    c2 = seed_org_connector(
        pg_conn, str(other_org), None, "slack_signal", "signal",
        config={"channel_id": "C123"}, credentials={"bot_token": "xoxb-2", "team_id": "T999"},
    )

    matches = tools.resolve_slack_connectors_for_event(pg_conn, "T999", "C123")

    assert {m["id"] for m in matches} == {c1, c2}
