"""Live smoke test against the real Claude API. Excluded by default; run explicitly with
`pytest -m live`. Self-skips if no ANTHROPIC_API_KEY is set.

Structural only -- whether the model proposes a change (or conservatively proposes nothing) is a
judgment call, not something to hard-assert on; this just confirms a real run completes cleanly
and, if it does propose something, that the proposal is well-formed and grounded.
"""

import pytest

from pmo_agents.config import settings
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.llm_client import ClaudeClient
from pmo_agents.task_update_agent.agent import run_task_update_scan
from tests.fixtures.status_fixtures import seed_task, seed_task_update

pytestmark = pytest.mark.live


def _require_api_key():
    if not settings.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY not set; skipping live model test")


def _project(conn, org_id):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
        (org_id, "Task Update Live Test Project"),
    ).fetchone()
    return str(row["id"])


def test_live_scan_proposes_a_grounded_status_change_for_a_completed_task(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "task_updates")
    project_id = _project(pg_conn, org_id)
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    seed_task_update(pg_conn, task_id, "Deployed to production this morning and confirmed working -- closing this out.")

    result = run_task_update_scan(pg_conn, org_id, project_id, llm_client=ClaudeClient())

    assert result["iteration_limit_reached"] is False
    total_touched = result["applied_count"] + result["suggested_count"]
    if total_touched > 0:
        log_row = pg_conn.execute(
            "SELECT field, rationale FROM task_update_log WHERE task_id = %s", (task_id,)
        ).fetchone()
        assert log_row is not None
        assert len(log_row["rationale"]) > 0
