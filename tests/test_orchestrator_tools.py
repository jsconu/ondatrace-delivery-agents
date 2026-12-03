"""DB-backed test for the one genuinely new state-tracking query in this design: the before/after
open-high-severity-risk-key fetch that lets resolve_conflict distinguish a genuinely new risk from
one Status already had the chance to reflect.
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from pmo_agents.orchestrator_agent import tools
from pmo_agents.risk_agent.tools import upsert_risk_from_candidate
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_milestone

NOW = datetime(2026, 6, 15, tzinfo=timezone.utc)


def _candidate(description, severity):
    return {"risk_description": description, "category": "schedule", "severity": severity, "evidence": []}


def test_fetch_open_high_severity_risk_keys_filters_severity_and_open_state(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    upsert_risk_from_candidate(pg_conn, project_id, "risk_high", _candidate("desc", "high"), None)
    upsert_risk_from_candidate(pg_conn, project_id, "risk_critical", _candidate("desc", "critical"), None)
    upsert_risk_from_candidate(pg_conn, project_id, "risk_medium", _candidate("desc", "medium"), None)

    keys = tools.fetch_open_high_severity_risk_keys(pg_conn, project_id)
    assert keys == {"risk_high", "risk_critical"}


def test_fetch_open_high_severity_risk_keys_excludes_closed_risks(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    upsert_risk_from_candidate(pg_conn, project_id, "risk_high", _candidate("desc", "high"), None)
    pg_conn.execute("UPDATE risk_register SET still_open = false WHERE project_id = %s", (project_id,))

    keys = tools.fetch_open_high_severity_risk_keys(pg_conn, project_id)
    assert keys == set()


def test_fetch_open_high_severity_risks_returns_full_rows(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    upsert_risk_from_candidate(pg_conn, project_id, "risk_high", _candidate("desc", "high"), None)

    rows = tools.fetch_open_high_severity_risks(pg_conn, project_id)
    assert len(rows) == 1
    assert rows[0]["risk_key"] == "risk_high"
    assert rows[0]["severity"] == "high"
    assert "id" in rows[0]


def test_fetch_nearest_upcoming_milestone_days_picks_the_soonest(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    seed_milestone(pg_conn, project_id, "Beta", target_date=date(2026, 7, 1))
    seed_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 6, 20))

    days = tools.fetch_nearest_upcoming_milestone_days(pg_conn, project_id, NOW, {})
    assert days == 5  # 2026-06-20 minus 2026-06-15


def test_fetch_nearest_upcoming_milestone_days_excludes_done_milestones(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    seed_milestone(pg_conn, project_id, "Done already", target_date=date(2026, 6, 16), status="done")
    seed_milestone(pg_conn, project_id, "Real next one", target_date=date(2026, 6, 25))

    days = tools.fetch_nearest_upcoming_milestone_days(pg_conn, project_id, NOW, {})
    assert days == 10


def test_fetch_nearest_upcoming_milestone_days_excludes_overdue_milestones(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    seed_milestone(pg_conn, project_id, "Already passed", target_date=date(2026, 6, 1))

    days = tools.fetch_nearest_upcoming_milestone_days(pg_conn, project_id, NOW, {})
    assert days is None


def test_fetch_nearest_upcoming_milestone_days_none_when_no_milestones(pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "P1")
    days = tools.fetch_nearest_upcoming_milestone_days(pg_conn, project_id, NOW, {})
    assert days is None


def test_log_decision_persists_conflict_fields(pg_conn, org_id):
    tools.log_decision(
        pg_conn, org_id, "conflict_check", {"project_id": "p1"},
        conflict_detected=True, resolution={"resolved_status": "at_risk"},
    )
    row = pg_conn.execute(
        "SELECT * FROM orchestration_log WHERE org_id = %s AND event_type = 'conflict_check'",
        (org_id,),
    ).fetchone()
    assert row["conflict_detected"] is True
    assert row["resolution"]["resolved_status"] == "at_risk"
