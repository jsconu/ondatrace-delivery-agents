import json

from tests.fixtures.portfolio_fixtures import seed_project


def _seed_log_entry(conn, org_id, event_type, routing_decision=None, project_id=None, conflict_detected=False, resolution=None):
    routing_decision = dict(routing_decision or {})
    if project_id:
        routing_decision["project_id"] = project_id
    conn.execute(
        "INSERT INTO orchestration_log (org_id, event_type, routing_decision, conflict_detected, resolution) "
        "VALUES (%s, %s, %s::jsonb, %s, %s::jsonb)",
        (org_id, event_type, json.dumps(routing_decision), conflict_detected, json.dumps(resolution or {})),
    )


def test_activity_shows_resolved_project_name_and_conflict_tag(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    _seed_log_entry(
        pg_conn, org_id, "scheduled_cycle_status",
        routing_decision={"agent_name": "status", "outcome": "dispatched"}, project_id=project_id,
    )
    _seed_log_entry(
        pg_conn, org_id, "conflict_check",
        routing_decision={"conflict_detected": True, "resolved_status": "at_risk"},
        project_id=project_id, conflict_detected=True, resolution={"resolved_status": "at_risk"},
    )
    _seed_log_entry(pg_conn, org_id, "portfolio_view")  # no project_id at all

    resp = client.get(f"/orgs/{org_id}/activity")
    assert resp.status_code == 200
    assert "scheduled_cycle_status" in resp.text
    assert "Status check completed." in resp.text
    assert "Conflict detected between Status and Risk" in resp.text
    assert "Project One" in resp.text
    assert resp.text.count("conflict-tag") == 1
    assert '"resolved_status": "at_risk"' in resp.text
    # The Bot column (Phase: Bot Activity rename) -- one real dispatch-derived label, one
    # Orchestrator-owned event, distinguishable in the same row order they were seeded.
    assert "<td>Status check</td>" in resp.text
    assert "<td>Orchestrator</td>" in resp.text


def test_activity_empty_state(client, org_id):
    resp = client.get(f"/orgs/{org_id}/activity")
    assert resp.status_code == 200
    assert "No activity logged for this org yet." in resp.text
