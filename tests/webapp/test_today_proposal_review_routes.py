"""Today's Accept button applies a proposal through state_change_execution; a proposal it cannot
apply stays open and the reviewer is told why."""

from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_task

EVIDENCE = [{"type": "meeting_transcript", "meeting_title": "Atlas sync",
             "excerpt": "the data-mapping task is finished"}]


def _task_proposal(pg_conn, org_id, current="in_progress"):
    project_id = seed_project(pg_conn, org_id, "Atlas")
    task_id = seed_task(pg_conn, project_id, "Data mapping", status="in_progress")
    proposal_id = create_state_change_proposal(
        pg_conn, org_id=org_id, project_id=project_id, target_type="task", target_id=task_id,
        field_name="status", current_value=current, proposed_value="done", rationale="Finished.",
        evidence_refs=EVIDENCE, impact_time={"upstream_milestones": ["Cutover"]}, proposed_by="meeting_agent",
    )
    return task_id, proposal_id


def _review(client, org_id, proposal_id, status):
    return client.post(
        f"/orgs/{org_id}/attention/proposals/{proposal_id}/review", data={"status": status}, follow_redirects=False,
    )


def test_the_project_page_shows_the_cited_excerpt_and_milestone_impact(client, pg_conn, org_id):
    _, proposal_id = _task_proposal(pg_conn, org_id)
    project_id = pg_conn.execute("SELECT project_id FROM state_change_proposals WHERE id = %s", (proposal_id,)).fetchone()["project_id"]

    # A per-source suggestion is reviewed on its project's page; portfolio reasoning decides Today.
    assert "the data-mapping task is finished" not in client.get(f"/orgs/{org_id}/today").text
    resp = client.get(f"/orgs/{org_id}/projects/{project_id}")

    assert resp.status_code == 200
    assert "the data-mapping task is finished" in resp.text and "Atlas sync" in resp.text
    assert "Could affect:</strong> Cutover" in resp.text


def test_accepting_applies_the_change(client, pg_conn, org_id):
    task_id, proposal_id = _task_proposal(pg_conn, org_id)

    resp = _review(client, org_id, proposal_id, "accepted")

    assert resp.status_code == 303 and "error" not in resp.headers["location"]
    assert pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()["status"] == "done"


def test_a_stale_proposal_is_not_applied_and_the_reviewer_sees_why(client, pg_conn, org_id):
    task_id, proposal_id = _task_proposal(pg_conn, org_id, current="not_started")

    resp = _review(client, org_id, proposal_id, "accepted")

    assert resp.status_code == 303 and "error=" in resp.headers["location"]
    assert pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()["status"] == "in_progress"
    assert pg_conn.execute(
        "SELECT status FROM state_change_proposals WHERE id = %s", (proposal_id,)
    ).fetchone()["status"] == "open"


def test_rejecting_changes_nothing(client, pg_conn, org_id):
    task_id, proposal_id = _task_proposal(pg_conn, org_id)

    _review(client, org_id, proposal_id, "rejected")

    assert pg_conn.execute("SELECT status FROM tasks WHERE id = %s", (task_id,)).fetchone()["status"] == "in_progress"
    assert pg_conn.execute(
        "SELECT status FROM state_change_proposals WHERE id = %s", (proposal_id,)
    ).fetchone()["status"] == "rejected"
