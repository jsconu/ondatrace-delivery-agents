from datetime import datetime, timedelta, timezone

from pmo_agents.status_agent.tools import fetch_status_history
from tests.fixtures.status_fixtures import seed_status_report


def _project(conn, org_id):
    row = conn.execute("INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)).fetchone()
    return str(row["id"])


def test_fetch_status_history_returns_all_rows_oldest_first(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    now = datetime.now(timezone.utc)
    seed_status_report(pg_conn, project_id, "on_track", created_at=now - timedelta(days=2))
    seed_status_report(pg_conn, project_id, "at_risk", created_at=now - timedelta(days=1))
    seed_status_report(pg_conn, project_id, "off_track", created_at=now)

    history = fetch_status_history(pg_conn, project_id)
    assert [h["overall_status"] for h in history] == ["on_track", "at_risk", "off_track"]


def test_fetch_status_history_empty_for_project_with_no_reports(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    assert fetch_status_history(pg_conn, project_id) == []
