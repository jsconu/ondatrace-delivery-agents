from pmo_agents.task_update_agent.tools import suggest_task_update, fetch_native_tasks
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.risk_fixtures import seed_task_dependency
from tests.fixtures.status_fixtures import seed_milestone, seed_task
from webapp.mascot_quotes import TASK_UPDATES_EMPTY_QUOTES, TASK_UPDATES_PENDING_QUOTES


class _FakeCtx:
    def __init__(self, project_id, operating_mode, tasks_by_id):
        self.project_id = project_id
        self.operating_mode = operating_mode
        self.native_tasks_by_id = tasks_by_id
        self.applied_count = 0
        self.suggested_count = 0


def _seed_pending_suggestion(conn, project_id, task_id, field="status", new_value="done"):
    ctx = _FakeCtx(project_id, "coaching", {str(t["id"]): t for t in fetch_native_tasks(conn, project_id)})
    result = suggest_task_update(conn, ctx, task_id, field, new_value, "A rationale.")
    return result["log_id"]


def test_task_updates_view_shows_pending_suggestion(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    _seed_pending_suggestion(pg_conn, project_id, task_id)

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/task-updates")
    assert resp.status_code == 200
    assert "Ship widget" in resp.text
    assert "in_progress" in resp.text
    assert "done" in resp.text
    assert "A rationale." in resp.text
    assert "agent-quote-bubble" in resp.text
    assert any(t.format(n=1, s="") in resp.text for t in TASK_UPDATES_PENDING_QUOTES)


def test_task_updates_view_shows_upstream_milestone_impact(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    upstream_task = seed_task(pg_conn, project_id, "Design API", status="in_progress")
    downstream_task = seed_task(pg_conn, project_id, "Build UI", status="not_started")
    seed_task_dependency(pg_conn, downstream_task, upstream_task)
    milestone_id = seed_milestone(pg_conn, project_id, "Launch")
    backlog_item_id = pg_conn.execute(
        "INSERT INTO backlog_items (project_id, linked_milestone_id) VALUES (%s, %s) RETURNING id",
        (project_id, milestone_id),
    ).fetchone()["id"]
    pg_conn.execute("UPDATE tasks SET backlog_item_id = %s WHERE id = %s", (backlog_item_id, downstream_task))
    _seed_pending_suggestion(pg_conn, project_id, upstream_task)

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/task-updates")

    assert resp.status_code == 200
    assert "Upstream of Launch" in resp.text


def test_task_updates_view_shows_no_impact_note_for_an_isolated_task(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Isolated task", status="in_progress")
    _seed_pending_suggestion(pg_conn, project_id, task_id)

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/task-updates")

    assert resp.status_code == 200
    assert "Upstream of" not in resp.text


def test_task_updates_view_empty_state(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/task-updates")
    assert resp.status_code == 200
    assert "No pending task update suggestions for this project." in resp.text
    assert "No task update history for this project yet." in resp.text
    assert any(q in resp.text for q in TASK_UPDATES_EMPTY_QUOTES)


def test_approve_route_applies_task_write_and_flips_status(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    log_id = _seed_pending_suggestion(pg_conn, project_id, task_id)

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/task-updates/{log_id}/approve",
        data={"reviewed_by": "Jane Doe"},
    )
    assert resp.status_code == 200  # follows the redirect
    assert "approved" in resp.text

    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "done"


def test_reject_route_leaves_task_untouched(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    log_id = _seed_pending_suggestion(pg_conn, project_id, task_id)

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/task-updates/{log_id}/reject",
        data={"reviewed_by": "Jane Doe"},
    )
    assert resp.status_code == 200
    assert "rejected" in resp.text

    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "in_progress"


def test_approve_route_shows_error_when_value_drifted(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    log_id = _seed_pending_suggestion(pg_conn, project_id, task_id)
    pg_conn.execute("UPDATE tasks SET status = 'blocked' WHERE id = %s", (task_id,))

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/task-updates/{log_id}/approve",
        data={"reviewed_by": "Jane Doe"},
    )
    assert resp.status_code == 200
    assert "flash-error" in resp.text

    row = pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()
    assert row["status"] == "blocked"


def test_task_updates_view_bogus_project_id_404(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/task-updates")
    assert resp.status_code == 404


def test_task_updates_view_project_from_other_org_404(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_project_id = seed_project(pg_conn, other_org_id, "Someone Else's Project")

    resp = client.get(f"/orgs/{org_id}/projects/{other_project_id}/task-updates")
    assert resp.status_code == 404


def test_project_detail_shows_pending_task_update_count(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    _seed_pending_suggestion(pg_conn, project_id, task_id)

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "Review actions" in resp.text
    assert "1 pending" in resp.text
