"""Tests for project-closure-on-deliverable-acceptance (PM-interview-calibrated, 2026-09-01):
accept_deliverable/close_project/fetch_unaccepted_epics are pure DB CRUD, no LLM involved -- a
human formally accepts an epic-level "deliverable," and closure is a deterministic gate on that,
not an agent judgment call.
"""

from pmo_agents.backlog_ba.tools import accept_deliverable, close_project, fetch_unaccepted_epics
from tests.fixtures.portfolio_fixtures import seed_project


def _seed_backlog_item(conn, project_id, title, item_type="epic"):
    row = conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status) VALUES (%s, %s, 'd', %s, 'confirmed_in_scope', 'r', 'backlog') "
        "RETURNING id",
        (project_id, title, item_type),
    ).fetchone()
    return str(row["id"])


def test_fetch_unaccepted_epics_excludes_non_epic_and_already_accepted(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    unaccepted_epic = _seed_backlog_item(pg_conn, project_id, "Epic A", item_type="epic")
    _seed_backlog_item(pg_conn, project_id, "Story A", item_type="story")
    accepted_epic = _seed_backlog_item(pg_conn, project_id, "Epic B", item_type="epic")
    accept_deliverable(pg_conn, project_id, accepted_epic, "Jane Doe")

    unaccepted = fetch_unaccepted_epics(pg_conn, project_id)
    ids = {str(u["id"]) for u in unaccepted}
    assert ids == {unaccepted_epic}


def test_accept_deliverable_sets_accepted_at_and_by(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    epic_id = _seed_backlog_item(pg_conn, project_id, "Epic A")

    result = accept_deliverable(pg_conn, project_id, epic_id, "Jane Doe")
    assert result == {"accepted": True}

    row = pg_conn.execute(
        "SELECT accepted_at, accepted_by FROM backlog_items WHERE id = %s", (epic_id,)
    ).fetchone()
    assert row["accepted_at"] is not None
    assert row["accepted_by"] == "Jane Doe"


def test_accept_deliverable_rejects_non_epic_item(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    story_id = _seed_backlog_item(pg_conn, project_id, "Story A", item_type="story")

    result = accept_deliverable(pg_conn, project_id, story_id, "Jane Doe")
    assert result == {"accepted": False}

    row = pg_conn.execute(
        "SELECT accepted_at FROM backlog_items WHERE id = %s", (story_id,)
    ).fetchone()
    assert row["accepted_at"] is None


def test_close_project_blocked_by_unaccepted_epic(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    _seed_backlog_item(pg_conn, project_id, "Epic A")

    result = close_project(pg_conn, org_id, project_id)
    assert result["closed"] is False
    assert len(result["unaccepted_epics"]) == 1

    status = pg_conn.execute("SELECT status FROM projects WHERE id = %s", (project_id,)).fetchone()["status"]
    assert status == "finalized"


def test_close_project_succeeds_once_all_epics_accepted(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    epic_id = _seed_backlog_item(pg_conn, project_id, "Epic A")
    accept_deliverable(pg_conn, project_id, epic_id, "Jane Doe")

    result = close_project(pg_conn, org_id, project_id)
    assert result == {"closed": True}

    row = pg_conn.execute(
        "SELECT status, closed_at FROM projects WHERE id = %s", (project_id,)
    ).fetchone()
    assert row["status"] == "closed"
    assert row["closed_at"] is not None


def test_close_project_with_no_epics_at_all_trivially_closes(pg_conn, org_id):
    # Documented limitation: nothing to gate on. Not engineered around -- see close_project's docstring.
    project_id = seed_project(pg_conn, org_id, "Project One")
    result = close_project(pg_conn, org_id, project_id)
    assert result == {"closed": True}


def test_close_project_rejects_project_not_yet_finalized(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One", status="draft")
    result = close_project(pg_conn, org_id, project_id)
    assert result["closed"] is False
    assert "must be finalized" in result["error"]


def test_close_project_is_idempotent_once_already_closed(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    close_project(pg_conn, org_id, project_id)  # no epics -- closes immediately

    result = close_project(pg_conn, org_id, project_id)
    assert result == {"closed": True, "already_closed": True}


def test_close_project_wrong_org_returns_not_found(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])

    result = close_project(pg_conn, other_org_id, project_id)
    assert result == {"closed": False, "error": "project not found"}
