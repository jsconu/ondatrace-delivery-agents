import pytest

from pmo_agents.entitlements import grant_entitlement
from pmo_agents.portfolio_agent import tools
from pmo_agents.portfolio_agent.agent import PortfolioRunContext
from tests.fixtures.portfolio_fixtures import seed_project


@pytest.fixture()
def portfolio_entitled_org_id(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "portfolio")
    return org_id


def _make_ctx(org_id, risk_group=None, attention_item=None):
    risk_groups = [risk_group] if risk_group else []
    attention_needed = [attention_item] if attention_item else []
    return PortfolioRunContext(
        org_id=org_id, now=None, project_names={}, project_buckets={},
        portfolio_health={"total_projects": 0}, attention_needed=attention_needed,
        attention_by_project_id={a["project_id"]: a for a in attention_needed},
        risk_groups=risk_groups, risk_groups_by_key={g["group_key"]: g for g in risk_groups},
        budget_rollup={"available": False}, trend="baseline",
    )


def test_save_portfolio_report_double_write_guard(pg_conn, org_id):
    ctx = _make_ctx(org_id)
    first = tools.save_portfolio_report(pg_conn, ctx, {})
    assert first["saved"] is True
    second = tools.save_portfolio_report(pg_conn, ctx, {})
    assert "error" in second

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM portfolio_reports WHERE org_id = %s", (org_id,)
    ).fetchone()["n"]
    assert count == 1


def test_save_portfolio_report_applies_valid_theme_and_reports_invalid_key(pg_conn, org_id):
    group = {"group_key": "riskgroup:p1:r1", "severity": "high", "project_count": 1, "theme": "default theme"}
    ctx = _make_ctx(org_id, risk_group=group)

    result = tools.save_portfolio_report(
        pg_conn, ctx,
        {"risk_group_themes": [
            {"group_key": "riskgroup:p1:r1", "theme": "overridden theme"},
            {"group_key": "bogus:key", "theme": "ignored"},
        ]},
    )
    assert result["saved"] is True
    assert result["invalid_group_keys"] == ["bogus:key"]
    assert group["theme"] == "overridden theme"

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM portfolio_reports WHERE org_id = %s", (org_id,)
    ).fetchone()["n"]
    assert count == 1


def test_save_portfolio_report_applies_valid_reason_summary_and_reports_invalid_project(pg_conn, org_id):
    attention_item = {"project_id": "p1", "score": 10, "reasons": ["off_track (weight 30)"]}
    ctx = _make_ctx(org_id, attention_item=attention_item)

    result = tools.save_portfolio_report(
        pg_conn, ctx,
        {"attention_reason_summaries": [
            {"project_id": "p1", "reason_summary": "custom summary"},
            {"project_id": "bogus", "reason_summary": "ignored"},
        ]},
    )
    assert result["saved"] is True
    assert result["invalid_project_ids"] == ["bogus"]
    assert attention_item["reason_summary"] == "custom summary"


def test_save_fallback_portfolio_report_writes_default_computed_data(pg_conn, org_id):
    group = {"group_key": "riskgroup:p1:r1", "severity": "high", "project_count": 1, "theme": "computed default theme"}
    ctx = _make_ctx(org_id, risk_group=group)

    result = tools.save_fallback_portfolio_report(pg_conn, ctx)
    assert result["saved"] is True

    row = pg_conn.execute(
        "SELECT top_risks FROM portfolio_reports WHERE id = %s", (result["portfolio_report_id"],)
    ).fetchone()
    assert row["top_risks"][0]["theme"] == "computed default theme"


def test_get_active_projects_filters_by_finalized_status(pg_conn, org_id):
    finalized_id = seed_project(pg_conn, org_id, "Finalized Project", status="finalized")
    seed_project(pg_conn, org_id, "Draft Project", status="draft")

    active = tools.get_active_projects(pg_conn, org_id)
    ids = {str(p["id"]) for p in active}
    assert finalized_id in ids
    assert len(active) == 1
