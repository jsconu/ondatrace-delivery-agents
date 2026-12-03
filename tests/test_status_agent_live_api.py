"""Live smoke test against the real Claude API. Excluded by default (see pyproject.toml
addopts); run explicitly with `pytest -m live`. Self-skips if no ANTHROPIC_API_KEY is set.
Asserts only structural properties since the classification itself is deterministic and already
covered offline -- this only checks that the model actually produces a real narrative.
"""

from datetime import date, timedelta

import pytest
from psycopg.types.json import Jsonb

from pmo_agents.config import settings
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.llm_client import ClaudeClient
from pmo_agents.status_agent.agent import run_status_check
from tests.fixtures.status_fixtures import seed_milestone, seed_task, seed_task_update

pytestmark = pytest.mark.live


def _require_api_key():
    if not settings.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY not set; skipping live model test")


def test_live_status_check_produces_a_real_report(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "status")

    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, objectives, status) "
        "VALUES (%s, %s, %s, 'finalized') RETURNING id",
        (org_id, "Campaign Tracker", Jsonb([])),
    ).fetchone()
    project_id = str(project_row["id"])

    seed_milestone(pg_conn, project_id, "Launch", target_date=date.today() + timedelta(days=30), owner="Jane")
    task_id = seed_task(pg_conn, project_id, "Build the dashboard", status="in_progress")
    seed_task_update(pg_conn, task_id, "Made good progress this week")

    client = ClaudeClient()
    result = run_status_check(pg_conn, org_id, project_id, llm_client=client)

    assert not result["iteration_limit_reached"]
    assert result["overall_status"] in ("on_track", "at_risk", "off_track", "insufficient_data")

    row = pg_conn.execute(
        "SELECT narrative_summary FROM status_reports WHERE id = %s", (result["status_report_id"],)
    ).fetchone()
    assert row is not None
    assert len(row["narrative_summary"]) > 0
