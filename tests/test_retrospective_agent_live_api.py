"""Live smoke test against the real Claude API. Excluded by default; run explicitly with
`pytest -m live`. Self-skips if no ANTHROPIC_API_KEY is set.

Structural only -- non-empty, structurally sensible overview/lessons, same limitation stated for
every other "no invented specifics"-style live check in this project.
"""

import pytest

from pmo_agents.backlog_ba.tools import accept_deliverable, close_project
from pmo_agents.config import settings
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.llm_client import ClaudeClient
from pmo_agents.retrospective_agent.agent import run_project_retrospective
from pmo_agents.risk_agent.tools import resolve_issue, upsert_issue_from_candidate
from tests.fixtures.status_fixtures import seed_status_report, seed_task, seed_task_update

pytestmark = pytest.mark.live


def _require_api_key():
    if not settings.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY not set; skipping live model test")


def _closed_project(conn, org_id):
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id",
        (org_id, "Retrospective Live Test Project"),
    ).fetchone()
    project_id = str(row["id"])

    epic_row = conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "scope_fit_reasoning, status) VALUES (%s, 'Reporting Dashboard', 'd', 'epic', "
        "'confirmed_in_scope', 'r', 'done') RETURNING id",
        (project_id,),
    ).fetchone()
    accept_deliverable(conn, project_id, str(epic_row["id"]), "pm@example.com")

    result = close_project(conn, org_id, project_id)
    assert result["closed"] is True
    return project_id


def test_live_retrospective_produces_sensible_non_empty_content(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "retrospective")
    project_id = _closed_project(pg_conn, org_id)

    seed_status_report(
        pg_conn, project_id, overall_status="on_track",
        narrative_summary="The reporting dashboard shipped on schedule.",
    )
    task_id = seed_task(pg_conn, project_id, "Ship reporting dashboard", status="done")
    seed_task_update(pg_conn, task_id, "Deployed to production, confirmed working.")

    issue_id_row = upsert_issue_from_candidate(
        pg_conn, project_id, "vendor_delay",
        {"risk_description": "A vendor API integration slipped by a week.", "category": "schedule",
         "severity": "medium", "evidence": []},
        "Escalated to the vendor's account manager.",
    )
    resolve_issue(pg_conn, project_id, issue_id_row, "pm@example.com", "Vendor delivered a week late but before launch.")

    result = run_project_retrospective(pg_conn, org_id, project_id, llm_client=ClaudeClient())

    assert result["retrospective_id"] is not None
    row = pg_conn.execute(
        "SELECT overview, lessons_learned FROM project_retrospectives WHERE id = %s",
        (result["retrospective_id"],),
    ).fetchone()
    assert len(row["overview"]) > 0
    assert isinstance(row["lessons_learned"], list)
    assert len(row["lessons_learned"]) > 0
