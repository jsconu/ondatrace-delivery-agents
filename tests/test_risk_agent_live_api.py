"""Live smoke test against the real Claude API. Excluded by default; run explicitly with
`pytest -m live`. Self-skips if no ANTHROPIC_API_KEY is set. Structural assertions only, since
risk detection is deterministic and already covered offline -- this only checks the model
actually produces grounded suggested_action text without crashing.
"""

from datetime import date, timedelta

import pytest
from psycopg.types.json import Jsonb

from pmo_agents.config import settings
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.llm_client import ClaudeClient
from pmo_agents.risk_agent.agent import run_risk_scan
from tests.fixtures.risk_fixtures import seed_task_dependency
from tests.fixtures.status_fixtures import seed_task

pytestmark = pytest.mark.live


def _require_api_key():
    if not settings.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY not set; skipping live model test")


def test_live_risk_scan_produces_a_real_issue_log_row(pg_conn, org_id):
    # dependency_chain is issue-classified (PM-interview-calibrated split, 2026-09-01) -- an
    # overdue chain fixture now lands in issue_log, not risk_register.
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "risk")

    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
        (org_id, "Campaign Tracker"),
    ).fetchone()
    project_id = str(project_row["id"])

    due = date.today() - timedelta(days=10)
    a = seed_task(pg_conn, project_id, "Design review", status="in_progress", due_date=due)
    b = seed_task(pg_conn, project_id, "Build feature", status="in_progress", due_date=due)
    seed_task_dependency(pg_conn, b, a)

    client = ClaudeClient()
    result = run_risk_scan(pg_conn, org_id, project_id, llm_client=client)

    assert not result["iteration_limit_reached"]
    assert result["issue_count"] >= 1

    row = pg_conn.execute(
        "SELECT issue_description FROM issue_log WHERE project_id = %s", (project_id,)
    ).fetchone()
    assert row is not None
    assert len(row["issue_description"]) > 0
