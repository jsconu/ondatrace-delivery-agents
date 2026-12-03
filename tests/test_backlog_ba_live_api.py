"""Live smoke test against the real Claude API. Excluded by default (see pyproject.toml
addopts); run explicitly with `pytest -m live`. Self-skips if no ANTHROPIC_API_KEY is set.

Asserts only structural properties (row counts, non-empty acceptance criteria) since exact LLM
wording/decomposition choices aren't asserted on — mirrors test_intake_live_api.py's approach.
"""

import pytest
from psycopg.types.json import Jsonb

from pmo_agents.backlog_ba.agent import run_initial_decomposition
from pmo_agents.config import settings
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.llm_client import ClaudeClient

pytestmark = pytest.mark.live


def _require_api_key():
    # Check the loaded settings, not os.environ directly — the key may only live in .env
    # (loaded by pydantic-settings), never exported as a real OS environment variable.
    if not settings.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY not set; skipping live model test")


def test_live_decomposition_produces_a_real_backlog(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "backlog_ba")

    objectives = [
        {"text": "Give every request an owner and a due date", "confidence": "confirmed"},
        {"text": "Let people see status without asking", "confidence": "confirmed"},
    ]
    scope_in = [{"text": "Shared request queue and status view", "confidence": "confirmed"}]
    scope_out = [{"text": "Budget/spend tracking", "confidence": "confirmed"}]

    project_row = pg_conn.execute(
        "INSERT INTO projects (org_id, project_name, objectives, scope_in, scope_out, status) "
        "VALUES (%s, %s, %s, %s, %s, 'finalized') RETURNING id",
        (org_id, "Campaign Tracker", Jsonb(objectives), Jsonb(scope_in), Jsonb(scope_out)),
    ).fetchone()
    project_id = str(project_row["id"])

    client = ClaudeClient()
    result = run_initial_decomposition(pg_conn, org_id, project_id, llm_client=client)

    assert not result["iteration_limit_reached"]

    rows = pg_conn.execute(
        "SELECT type, acceptance_criteria FROM backlog_items WHERE project_id = %s", (project_id,)
    ).fetchall()
    stories = [r for r in rows if r["type"] == "story"]
    assert len(stories) >= 2
    for story in stories:
        assert len(story["acceptance_criteria"]) > 0
