from pmo_agents.entitlements import grant_entitlement
from tests.fixtures.personas import FakeLLMClient, text_result
from tests.fixtures.portfolio_fixtures import seed_portfolio_report_row, seed_project
from tests.fixtures.status_fixtures import seed_status_report
from webapp.deps import get_llm_client
from webapp.main import app


def test_portfolio_page_renders_seeded_report(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Widget Launch")

    health = {
        "on_track": {"count": 1, "pct": 0.5},
        "at_risk": {"count": 1, "pct": 0.5},
        "off_track": {"count": 0, "pct": 0.0},
        "insufficient_data": {"count": 0, "pct": 0.0},
        "stale_no_recent_data": {"count": 0, "pct": 0.0},
        "total_projects": 2,
    }
    attention_needed = [
        {"project_id": project_id, "project_name": "Widget Launch", "score": 42, "reasons": ["at_risk (weight 15)"]}
    ]
    top_risks = [
        {
            "group_key": "riskgroup:1", "severity": "high", "category": "schedule", "project_count": 1,
            "theme": "Vendor integration is behind schedule", "source": "risk_register",
            "projects": [{"project_id": project_id, "project_name": "Widget Launch",
                          "risk_key": "vendor_delay", "risk_description": "Vendor is 3 weeks behind"}],
        }
    ]
    seed_portfolio_report_row(
        pg_conn, org_id, portfolio_health=health, attention_needed=attention_needed,
        top_risks=top_risks, trend="degrading",
    )

    resp = client.get(f"/orgs/{org_id}/portfolio/health")
    assert resp.status_code == 200
    assert "degrading" in resp.text
    assert "Widget Launch" in resp.text
    assert "Vendor integration is behind schedule" in resp.text
    assert "Vendor is 3 weeks behind" in resp.text


def test_portfolio_health_section_lists_real_project_names_with_links_under_each_bucket(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "On Track Project")
    seed_status_report(pg_conn, project_id, "on_track")
    health = {b: {"count": 0, "pct": 0.0} for b in
              ("on_track", "at_risk", "off_track", "insufficient_data", "stale_no_recent_data")}
    health["total_projects"] = 0
    seed_portfolio_report_row(pg_conn, org_id, portfolio_health=health)

    resp = client.get(f"/orgs/{org_id}/portfolio/health")
    assert resp.status_code == 200
    # Deliberately computed live (not from the seeded, now-stale report's zeroed-out counts) --
    # the real project shows up under its real bucket with a working link, and the badge text is
    # humanized rather than raw snake_case.
    assert "On Track" in resp.text
    assert f'/orgs/{org_id}/projects/{project_id}' in resp.text
    assert "On Track Project" in resp.text


def test_portfolio_export_pdf_returns_a_pdf_response_with_the_real_data(
    client, pg_conn, org_id, fake_pdf_renderer,
):
    project_id = seed_project(pg_conn, org_id, "Widget Launch")
    health = {
        "on_track": {"count": 1, "pct": 1.0}, "at_risk": {"count": 0, "pct": 0.0},
        "off_track": {"count": 0, "pct": 0.0}, "insufficient_data": {"count": 0, "pct": 0.0},
        "stale_no_recent_data": {"count": 0, "pct": 0.0}, "total_projects": 1,
    }
    attention_needed = [{"project_id": project_id, "project_name": "Widget Launch", "score": 10, "reasons": ["at_risk (weight 15)"]}]
    seed_portfolio_report_row(pg_conn, org_id, portfolio_health=health, attention_needed=attention_needed)

    resp = client.get(f"/orgs/{org_id}/portfolio/export.pdf")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert "attachment" in resp.headers["content-disposition"]
    assert resp.content == fake_pdf_renderer.fixed_bytes

    assert len(fake_pdf_renderer.rendered_html) == 1
    assert "Widget Launch" in fake_pdf_renderer.rendered_html[0]
    audit = pg_conn.execute(
        "SELECT object_type,object_id,action,destination FROM resource_access_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert audit["object_type"] == "portfolio"
    assert str(audit["object_id"]) == str(org_id)
    assert audit["action"] == "export_pdf"
    assert audit["destination"] == "browser"


def test_portfolio_export_pdf_themed_includes_the_real_theme_banner(
    client, pg_conn, org_id, test_user, fake_pdf_renderer,
):
    """Mirrors test_projects_routes.py's own themed-export test -- proves the wiring reaches the
    portfolio route too, reusing the same THEME_DISPLAY/pick_theme_quote functions."""
    from fastapi import Request

    from pmo_agents.gamification.levels import compute_user_level
    from webapp.auth import get_current_user

    def _override_with_level(request: Request):
        request.state.user_level = compute_user_level(pg_conn, test_user["id"], total_points=0)
        return test_user

    app.dependency_overrides[get_current_user] = _override_with_level

    project_id = seed_project(pg_conn, org_id, "Widget Launch")
    health = {
        "on_track": {"count": 1, "pct": 1.0}, "at_risk": {"count": 0, "pct": 0.0},
        "off_track": {"count": 0, "pct": 0.0}, "insufficient_data": {"count": 0, "pct": 0.0},
        "stale_no_recent_data": {"count": 0, "pct": 0.0}, "total_projects": 1,
    }
    attention_needed = [{"project_id": project_id, "project_name": "Widget Launch", "score": 10, "reasons": ["at_risk (weight 15)"]}]
    seed_portfolio_report_row(pg_conn, org_id, portfolio_health=health, attention_needed=attention_needed)

    resp = client.get(f"/orgs/{org_id}/portfolio/export.pdf?themed=1")
    assert resp.status_code == 200
    html = fake_pdf_renderer.rendered_html[0]
    assert "ROBOT MODE" in html
    assert "data:image/png;base64," in html  # the themed banner's monogram badge icon


def test_portfolio_export_pdf_org_without_access_returns_403(client):
    resp = client.get("/orgs/00000000-0000-0000-0000-000000000000/portfolio/export.pdf")
    assert resp.status_code == 403


def test_portfolio_page_empty_state_when_no_report(client, org_id):
    resp = client.get(f"/orgs/{org_id}/portfolio/health")
    assert resp.status_code == 200
    assert "No portfolio rollup has been run" in resp.text


def test_portfolio_page_shows_connect_a_docs_account_prompt_when_none_connected(client, org_id):
    resp = client.get(f"/orgs/{org_id}/portfolio/health")
    assert "Connect a docs account to export" in resp.text


def test_portfolio_export_doc_creates_a_real_doc_and_redirects_with_link(
    client, pg_conn, org_id, test_user, fake_docs_client,
):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    seed_portfolio_report_row(pg_conn, org_id)

    resp = client.post(f"/orgs/{org_id}/portfolio/export-doc/{connection_id}", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/portfolio/health?doc_exported=")
    assert len(fake_docs_client.created_documents) == 1

    row = pg_conn.execute(
        "SELECT source_type, source_id FROM doc_exports WHERE user_docs_connection_id = %s", (connection_id,)
    ).fetchone()
    assert row["source_type"] == "portfolio"
    assert row["source_id"] == str(org_id)
    audit = pg_conn.execute(
        "SELECT object_type,object_id,action,destination FROM resource_access_events ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert audit["object_type"] == "portfolio"
    assert str(audit["object_id"]) == str(org_id)
    assert audit["action"] == "export_document"
    assert audit["destination"] == "google"


def test_portfolio_export_doc_second_call_updates_in_place(client, pg_conn, org_id, test_user, fake_docs_client):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    seed_portfolio_report_row(pg_conn, org_id)

    client.post(f"/orgs/{org_id}/portfolio/export-doc/{connection_id}", follow_redirects=False)
    client.post(f"/orgs/{org_id}/portfolio/export-doc/{connection_id}", follow_redirects=False)

    assert len(fake_docs_client.created_documents) == 1
    assert len(fake_docs_client.updated_documents) == 1
    count = pg_conn.execute("SELECT count(*) AS n FROM doc_exports").fetchone()["n"]
    assert count == 1


def test_portfolio_export_doc_bogus_connection_id_shows_error(client, pg_conn, org_id):
    resp = client.post(
        f"/orgs/{org_id}/portfolio/export-doc/00000000-0000-0000-0000-000000000000", follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/portfolio/health?error=")


def test_run_scan_button_present_on_the_page(client, org_id):
    resp = client.get(f"/orgs/{org_id}/portfolio/health")
    assert 'action="/orgs/%s/portfolio/run-scan"' % org_id in resp.text


def test_run_portfolio_scan_not_entitled_redirects_with_error(client, pg_conn, org_id):
    # org_id has no entitlements granted by default (unlike entitled_org_id).
    resp = client.post(f"/orgs/{org_id}/portfolio/run-scan", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/portfolio/health?error=")


def test_run_portfolio_scan_success_creates_a_report_and_redirects(client, pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "portfolio")
    seed_project(pg_conn, org_id, "Widget Launch")

    # No tool calls -> the agent's own loop ends immediately and its fallback save fires,
    # guaranteeing exactly one portfolio_reports row -- this tests the ROUTE's wiring/redirect,
    # not the agent's own tool-use behavior (already covered by test_portfolio_agent_scripted.py).
    fake_llm = FakeLLMClient([text_result("nothing to report")])
    app.dependency_overrides[get_llm_client] = lambda: fake_llm
    try:
        resp = client.post(f"/orgs/{org_id}/portfolio/run-scan", follow_redirects=False)
    finally:
        del app.dependency_overrides[get_llm_client]

    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/portfolio/health"

    follow = client.get(f"/orgs/{org_id}/portfolio/health")
    assert "No portfolio rollup has been run" not in follow.text


def test_portfolio_page_org_without_access_returns_403(client):
    # An org the logged-in test_user has no user_orgs grant for -- require_org_access must reject
    # this before the route body ever runs, distinct from the "real org, no report yet" empty state.
    resp = client.get("/orgs/00000000-0000-0000-0000-000000000000/portfolio")
    assert resp.status_code == 403


def test_portfolio_page_resource_conflict_group_renders_without_risk_description(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Widget Launch")
    top_risks = [
        {
            "group_key": "resource_conflict:jane", "severity": "medium", "category": "resource",
            "project_count": 3, "theme": "'Jane' has blocked/overdue tasks across 3 projects",
            "source": "resource_conflict",
            "projects": [{"project_id": project_id, "project_name": "Widget Launch",
                          "troubled_task_ids": ["t1", "t2"], "troubled_task_count": 2}],
        }
    ]
    health = {b: {"count": 0, "pct": 0.0} for b in
              ("on_track", "at_risk", "off_track", "insufficient_data", "stale_no_recent_data")}
    health["total_projects"] = 0
    seed_portfolio_report_row(pg_conn, org_id, portfolio_health=health, top_risks=top_risks)

    resp = client.get(f"/orgs/{org_id}/portfolio/health")
    assert resp.status_code == 200
    assert "2 troubled task(s)" in resp.text


def test_portfolio_page_renders_real_budget_rollup(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Budgeted Project")
    health = {b: {"count": 0, "pct": 0.0} for b in
              ("on_track", "at_risk", "off_track", "insufficient_data", "stale_no_recent_data")}
    health["total_projects"] = 0
    budget_rollup = {
        "available": True,
        "total_budget": 5000,
        "total_spend": 6000,
        "projects": [
            {
                "project_id": project_id, "project_name": "Budgeted Project",
                "budget_amount": 5000, "total_spend": 6000, "pct_used": 1.2, "status": "over_budget",
            }
        ],
    }
    seed_portfolio_report_row(pg_conn, org_id, portfolio_health=health, budget_rollup=budget_rollup)

    resp = client.get(f"/orgs/{org_id}/portfolio/health")
    assert resp.status_code == 200
    assert "Budgeted Project" in resp.text
    # Deliberately updated: the badge's visible TEXT is now humanized ("Over Budget"), even
    # though the CSS class name itself (badge-over_budget) still carries the raw snake_case value.
    assert "Over Budget" in resp.text
    assert "120%" in resp.text


def test_portfolio_page_budget_stub_message_when_unavailable(client, pg_conn, org_id):
    health = {b: {"count": 0, "pct": 0.0} for b in
              ("on_track", "at_risk", "off_track", "insufficient_data", "stale_no_recent_data")}
    health["total_projects"] = 0
    budget_rollup = {"available": False, "reason": "no budget_amount or actual spend data recorded for any active project"}
    seed_portfolio_report_row(pg_conn, org_id, portfolio_health=health, budget_rollup=budget_rollup)

    resp = client.get(f"/orgs/{org_id}/portfolio/health")
    assert resp.status_code == 200
    assert "no budget_amount or actual spend data recorded" in resp.text



def test_portfolio_export_provider_exception_detail_never_enters_redirect_url(
    client, pg_conn, org_id, test_user, fake_docs_client,
):
    from pmo_agents.docs_export.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )
    seed_portfolio_report_row(pg_conn, org_id)

    def fail_create(*args, **kwargs):
        raise RuntimeError("SECRET-PROVIDER-TOKEN patient portfolio detail")

    fake_docs_client.create_document = fail_create
    resp = client.post(
        f"/orgs/{org_id}/portfolio/export-doc/{connection_id}",
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]
    assert "SECRET-PROVIDER-TOKEN" not in resp.headers["location"]
    assert "patient%20portfolio%20detail" not in resp.headers["location"]
    assert pg_conn.execute(
        "SELECT 1 FROM resource_access_events WHERE org_id=%s", (org_id,)
    ).fetchone() is None
