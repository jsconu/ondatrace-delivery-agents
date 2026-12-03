from datetime import date, timedelta

from pmo_agents.backlog_ba.change_control import queue_milestone_change
from pmo_agents.schedule.tools import create_milestone
from tests.fixtures.portfolio_fixtures import seed_project


def _committed_milestone(conn, project_id, name="Launch"):
    return create_milestone(conn, project_id, name, target_date=date.today() + timedelta(days=30))


def _seed_pending_request(conn, project_id, milestone_id, title="New feature"):
    tool_input = {
        "title": title, "description": "d", "type": "story", "scope_fit": "confirmed_in_scope",
        "scope_fit_reasoning": "A rationale.", "acceptance_criteria": ["works"],
        "linked_milestone_id": milestone_id,
    }
    impact = {"milestone_id": milestone_id, "milestone_name": "Launch", "change_type": "new_item"}
    result = queue_milestone_change(conn, project_id, tool_input, impact)
    return result["change_request_id"]


def test_milestone_changes_view_shows_pending_request(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _committed_milestone(pg_conn, project_id)
    _seed_pending_request(pg_conn, project_id, milestone_id)

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/change-requests")
    assert resp.status_code == 200
    assert "Launch" in resp.text
    assert "New feature" in resp.text
    assert "A rationale." in resp.text


def test_milestone_changes_view_empty_state(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/change-requests")
    assert resp.status_code == 200
    assert "No pending milestone change requests for this project." in resp.text
    assert "No milestone change request history for this project yet." in resp.text


def test_approve_route_applies_the_real_write_and_flips_status(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _committed_milestone(pg_conn, project_id)
    request_id = _seed_pending_request(pg_conn, project_id, milestone_id)

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/change-requests/{request_id}/approve",
        data={"reviewed_by": "Jane Doe"},
    )
    assert resp.status_code == 200  # follows the redirect
    assert "approved" in resp.text

    row = pg_conn.execute(
        "SELECT count(*) AS n FROM backlog_items WHERE project_id = %s AND title = 'New feature'",
        (project_id,),
    ).fetchone()
    assert row["n"] == 1


def test_reject_route_leaves_nothing_written(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _committed_milestone(pg_conn, project_id)
    request_id = _seed_pending_request(pg_conn, project_id, milestone_id)

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/change-requests/{request_id}/reject",
        data={"reviewed_by": "Jane Doe"},
    )
    assert resp.status_code == 200
    assert "rejected" in resp.text

    row = pg_conn.execute(
        "SELECT count(*) AS n FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row["n"] == 0


def test_reject_route_bogus_request_id_shows_error(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/change-requests/00000000-0000-0000-0000-000000000000/reject",
        data={"reviewed_by": "Jane Doe"},
    )
    assert resp.status_code == 200
    assert "flash-error" in resp.text


def test_milestone_changes_view_bogus_project_id_404(client, org_id):
    resp = client.get(f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/change-requests")
    assert resp.status_code == 404


def test_milestone_changes_view_project_from_other_org_404(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])
    other_project_id = seed_project(pg_conn, other_org_id, "Someone Else's Project")

    resp = client.get(f"/orgs/{org_id}/projects/{other_project_id}/change-requests")
    assert resp.status_code == 404


def test_project_detail_shows_pending_milestone_change_count(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    milestone_id = _committed_milestone(pg_conn, project_id)
    _seed_pending_request(pg_conn, project_id, milestone_id)

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")
    assert resp.status_code == 200
    assert "Commitments" in resp.text
    assert "1 pending" in resp.text
