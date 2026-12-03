"""Live smoke test against the real Claude API. Excluded by default; run explicitly with
`pytest -m live`. Self-skips if no ANTHROPIC_API_KEY is set.

Structural only -- non-empty, structurally sensible narrative text, same limitation stated for
every other "no invented specifics"-style live check in this project.
"""

import pytest

from pmo_agents.config import settings
from pmo_agents.digest.agent import run_digest_generation
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.llm_client import ClaudeClient
from tests.fixtures.status_fixtures import seed_status_report, seed_task, seed_task_update

pytestmark = pytest.mark.live


def _require_api_key():
    if not settings.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY not set; skipping live model test")


def _project(conn, org_id):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
        (org_id, "Digest Live Test Project"),
    ).fetchone()
    return str(row["id"])


def test_live_digest_produces_sensible_non_empty_narrative(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "digest")
    project_id = _project(pg_conn, org_id)
    seed_status_report(
        pg_conn, project_id, overall_status="off_track",
        narrative_summary="The launch milestone slipped by two weeks due to a vendor delay.",
    )
    task_id = seed_task(pg_conn, project_id, "Ship widget", status="in_progress")
    seed_task_update(pg_conn, task_id, "Deployed to production this morning, confirmed working.")
    pg_conn.execute(
        "INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, "
        "first_detected_date) VALUES (%s, 'r1', 'Vendor integration is 3 weeks behind.', "
        "'schedule', 'high', current_date)",
        (project_id,),
    )

    result = run_digest_generation(pg_conn, org_id, "daily", llm_client=ClaudeClient())

    assert result["notification_id"] is not None
    row = pg_conn.execute(
        "SELECT title, body FROM notifications WHERE id = %s", (result["notification_id"],)
    ).fetchone()
    assert len(row["title"]) > 0
    assert len(row["body"]) > 0
