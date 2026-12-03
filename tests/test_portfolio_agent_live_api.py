"""Live smoke test against the real Claude API. Excluded by default; run explicitly with
`pytest -m live`. Self-skips if no ANTHROPIC_API_KEY is set. Structural assertions only, since
the rollup math is deterministic and already covered offline -- this only checks the model
produces real theme/reason text without crashing.
"""

import pytest

from pmo_agents.config import settings
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.llm_client import ClaudeClient
from pmo_agents.portfolio_agent.aggregation import BUCKETS
from pmo_agents.portfolio_agent.agent import run_portfolio_rollup
from pmo_agents.risk_agent.tools import upsert_risk_from_candidate
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_status_report, seed_task

pytestmark = pytest.mark.live


def _require_api_key():
    if not settings.anthropic_api_key:
        pytest.skip("ANTHROPIC_API_KEY not set; skipping live model test")


def test_live_rollup_produces_a_real_report(pg_conn, org_id):
    _require_api_key()
    grant_entitlement(pg_conn, org_id, "portfolio")

    p1 = seed_project(pg_conn, org_id, "Campaign Tracker")
    seed_status_report(pg_conn, p1, overall_status="off_track", narrative_summary="Launch milestone passed without completion.")
    upsert_risk_from_candidate(
        pg_conn, p1, "vendor_delay",
        {"risk_description": "Vendor integration is 3 weeks behind and blocks the launch milestone.",
         "category": "dependency", "severity": "high", "evidence": []},
        None,
    )

    p2 = seed_project(pg_conn, org_id, "Internal Tools Revamp")
    seed_status_report(pg_conn, p2, overall_status="on_track", narrative_summary="Work is progressing steadily.")

    for i, pid in enumerate((p1, p2)):
        seed_task(pg_conn, pid, f"Shared owner task {i}", owner="Jane", status="blocked")

    client = ClaudeClient()
    result = run_portfolio_rollup(pg_conn, org_id, llm_client=client)

    assert not result["iteration_limit_reached"]
    assert result["portfolio_report_id"] is not None
    for bucket in BUCKETS:
        assert bucket in result["portfolio_health"]

    row = pg_conn.execute(
        "SELECT top_risks FROM portfolio_reports WHERE id = %s", (result["portfolio_report_id"],)
    ).fetchone()
    assert len(row["top_risks"]) > 0
    for entry in row["top_risks"]:
        assert len(entry["theme"]) > 0
