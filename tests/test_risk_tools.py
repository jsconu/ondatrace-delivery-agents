from pmo_agents.risk_agent.tools import (
    close_stale_risks,
    fetch_existing_risk_keys,
    fetch_issue_history,
    fetch_risk_history,
    mark_issue_wont_fix,
    upsert_issue_from_candidate,
    upsert_risk_from_candidate,
)

CANDIDATE = {"risk_description": "d", "category": "schedule", "severity": "medium", "evidence": [{"a": 1}]}


def _project(conn, org_id):
    row = conn.execute("INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)).fetchone()
    return str(row["id"])


def test_upsert_preserves_first_detected_date_and_updates_other_fields(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    upsert_risk_from_candidate(pg_conn, project_id, "k1", CANDIDATE, None)
    row1 = pg_conn.execute(
        "SELECT first_detected_date FROM risk_register WHERE project_id = %s AND risk_key = 'k1'",
        (project_id,),
    ).fetchone()

    upsert_risk_from_candidate(pg_conn, project_id, "k1", {**CANDIDATE, "severity": "high"}, "do something")
    row2 = pg_conn.execute(
        "SELECT first_detected_date, severity, suggested_action FROM risk_register "
        "WHERE project_id = %s AND risk_key = 'k1'",
        (project_id,),
    ).fetchone()

    assert row1["first_detected_date"] == row2["first_detected_date"]
    assert row2["severity"] == "high"
    assert row2["suggested_action"] == "do something"


def test_upsert_does_not_create_duplicate_rows_for_same_risk_key(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    upsert_risk_from_candidate(pg_conn, project_id, "k1", CANDIDATE, None)
    upsert_risk_from_candidate(pg_conn, project_id, "k1", CANDIDATE, None)
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM risk_register WHERE project_id = %s AND risk_key = 'k1'",
        (project_id,),
    ).fetchone()["n"]
    assert count == 1


def test_detector_silence_moves_risk_to_needs_confirmation(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    upsert_risk_from_candidate(pg_conn, project_id, "k1", CANDIDATE, None)
    upsert_risk_from_candidate(pg_conn, project_id, "k2", CANDIDATE, None)

    close_stale_risks(pg_conn, project_id, {"k1"})  # k2 not re-detected this run

    row_k1 = pg_conn.execute(
        "SELECT still_open, lifecycle_status FROM risk_register WHERE project_id = %s AND risk_key = 'k1'",
        (project_id,),
    ).fetchone()
    row_k2 = pg_conn.execute(
        "SELECT still_open, lifecycle_status FROM risk_register WHERE project_id = %s AND risk_key = 'k2'",
        (project_id,),
    ).fetchone()
    assert row_k1["still_open"] is True
    assert row_k1["lifecycle_status"] == "active"
    assert row_k2["still_open"] is True
    assert row_k2["lifecycle_status"] == "needs_confirmation"


def test_fetch_existing_risk_keys_returns_current_keys(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    upsert_risk_from_candidate(pg_conn, project_id, "k1", CANDIDATE, None)
    keys = fetch_existing_risk_keys(pg_conn, project_id)
    assert keys == {"k1"}


def test_fetch_risk_history_preserves_active_and_needs_confirmation_rows(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    upsert_risk_from_candidate(pg_conn, project_id, "k1", CANDIDATE, None)
    upsert_risk_from_candidate(pg_conn, project_id, "k2", CANDIDATE, None)
    close_stale_risks(pg_conn, project_id, {"k1"})  # k2 needs confirmation, not auto-resolution

    history = fetch_risk_history(pg_conn, project_id)
    assert {r["risk_key"] for r in history} == {"k1", "k2"}
    assert {r["still_open"] for r in history} == {True}
    assert {r["lifecycle_status"] for r in history} == {"active", "needs_confirmation"}


def test_fetch_risk_history_empty_for_project_with_no_risks(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    assert fetch_risk_history(pg_conn, project_id) == []


def test_fetch_issue_history_returns_all_rows_regardless_of_status(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    upsert_issue_from_candidate(pg_conn, project_id, "i1", CANDIDATE, None)
    upsert_issue_from_candidate(pg_conn, project_id, "i2", CANDIDATE, None)
    mark_issue_wont_fix(pg_conn, project_id, _issue_id(pg_conn, project_id, "i2"), "pm@example.com")

    history = fetch_issue_history(pg_conn, project_id)
    assert {i["issue_key"] for i in history} == {"i1", "i2"}
    assert {i["status"] for i in history} == {"open", "wont_fix"}


def _issue_id(conn, project_id, issue_key):
    row = conn.execute(
        "SELECT id FROM issue_log WHERE project_id = %s AND issue_key = %s", (project_id, issue_key)
    ).fetchone()
    return str(row["id"])
