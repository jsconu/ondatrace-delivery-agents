"""Pilot overview and reporting: useful facts, honest gaps, scoped shared content."""

from datetime import date, datetime, timedelta, timezone

from psycopg.types.json import Jsonb

from pmo_agents.config import settings
from pmo_agents.state_change_proposals import create_state_change_proposal
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_milestone, seed_status_report, seed_task
from webapp.report_drafts import build_report
from webapp.work_overview import project_snapshots


def _manager(conn, project, user):
    conn.execute("INSERT INTO project_members(project_id, user_id, role) VALUES (%s,%s,'manager')",
                 (project, user["id"]))


def test_assigned_manager_and_delivery_facts_agree_across_pages(client, pg_conn, org_id, test_user):
    project = seed_project(pg_conn, org_id, "Atlas")
    _manager(pg_conn, project, test_user)
    pg_conn.execute("UPDATE projects SET target_completion_date = '2026-12-01' WHERE id = %s", (project,))
    seed_task(pg_conn, project, "Done", status="done")
    seed_task(pg_conn, project, "Still doing", status="in_progress")
    seed_milestone(pg_conn, project, "Release", date(2026, 11, 1))
    for path in ("projects", "portfolio", f"projects/{project}"):
        page = client.get(f"/orgs/{org_id}/{path}")
        assert page.status_code == 200
        assert test_user["email"] in page.text and "50%" in page.text
        assert "status-draft" in page.text
    detail = client.get(f"/orgs/{org_id}/projects/{project}").text
    assert "At a glance" in detail and "Release" in detail


def test_old_green_health_is_flagged_and_completed_milestones_are_skipped(pg_conn, org_id):
    project = seed_project(pg_conn, org_id, "Atlas")
    now = datetime.now(timezone.utc)
    seed_status_report(pg_conn, project, "on_track", created_at=now - timedelta(days=90))
    seed_milestone(pg_conn, project, "Already delivered", now.date() - timedelta(days=4), status="done")
    seed_milestone(pg_conn, project, "Overdue review", now.date() - timedelta(days=2))
    seed_milestone(pg_conn, project, "Launch", now.date() + timedelta(days=5))
    facts = project_snapshots(pg_conn, org_id, [project], now)[project]
    assert facts["health_label"] == "Needs an update"
    assert facts["percent_complete"] is None and facts["needs_update"]
    assert facts["next_milestone"]["name"] == "Overdue review"
    assert [m["name"] for m in facts["milestones"]] == ["Overdue review", "Launch"]


def test_projects_search_health_and_empty_filter_state(client, pg_conn, org_id, test_user):
    atlas = seed_project(pg_conn, org_id, "Atlas")
    seed_project(pg_conn, org_id, "Beacon")
    _manager(pg_conn, atlas, test_user)
    seed_status_report(pg_conn, atlas, "at_risk")
    page = client.get(f"/orgs/{org_id}/projects", params={"q": test_user["email"], "health": "at_risk"})
    assert "Atlas" in page.text and "Beacon" not in page.text
    page = client.get(f"/orgs/{org_id}/projects", params={"q": "missing"})
    assert "No projects match" in page.text and "No verified projects yet" not in page.text
    portfolio = client.get(f"/orgs/{org_id}/portfolio", params={"q": test_user["email"], "health": "at_risk"})
    assert portfolio.status_code == 200
    assert "1 active project" in portfolio.text
    assert "Atlas" in portfolio.text


def test_status_report_is_editable_and_available_with_advanced_reports_paused(client, pg_conn, org_id, monkeypatch):
    monkeypatch.setattr(settings, "pilot_paused_features", ["reports", "exports"])
    project = seed_project(pg_conn, org_id, "Atlas")
    for path in (f"projects/{project}/status-draft", "portfolio/status-draft"):
        page = client.get(f"/orgs/{org_id}/{path}")
        assert page.status_code == 200
        assert "Copy report" in page.text and "Download text" in page.text and "Print / save PDF" in page.text
        assert 'id="report-text"' in page.text and "readonly" not in page.text
        assert "Not assigned" in page.text and "Not set" in page.text and "Check before sharing" in page.text


def test_report_filters_private_and_unconfirmed_updates_even_for_source_owner(client, pg_conn, org_id, test_user):
    project = seed_project(pg_conn, org_id, "Atlas")
    message = pg_conn.execute(
        "INSERT INTO inbox_messages(org_id, source, body, is_personal, owner_user_id) "
        "VALUES (%s,'email','Private supporting text',true,%s) RETURNING id", (org_id, test_user["id"]),
    ).fetchone()["id"]
    for description, refs, accepted in [
        ("Private confirmed item", [{"message_id": str(message)}], True),
        ("Public confirmed item", [], True),
        ("Unconfirmed item", [], False),
    ]:
        proposal = create_state_change_proposal(
            pg_conn, org_id=org_id, project_id=project, target_type="risk", field_name="create",
            proposed_value={"description": description, "severity": "high"}, rationale="Observed",
            evidence_refs=refs)
        if accepted:
            pg_conn.execute("UPDATE state_change_proposals SET status='accepted', reviewed_at=now() WHERE id=%s", (proposal,))
    page = client.get(f"/orgs/{org_id}/projects/{project}/status-draft").text
    assert "Public confirmed item" in page
    assert "Private confirmed item" not in page and "Private supporting text" not in page
    assert "Unconfirmed item" not in page


def test_reports_respect_org_and_area_access(member_client, pg_conn, org_id, member_user):
    project = seed_project(pg_conn, org_id, "Atlas")
    other_org = str(pg_conn.execute("INSERT INTO orgs(name) VALUES ('Other') RETURNING id").fetchone()["id"])
    other = seed_project(pg_conn, other_org, "Secret")
    assert member_client.get(f"/orgs/{org_id}/projects/{other}/status-draft").status_code == 404
    pg_conn.execute("UPDATE user_orgs SET can_access_portfolio=false WHERE org_id=%s AND user_id=%s",
                    (org_id, member_user["id"]))
    assert member_client.get(f"/orgs/{org_id}/portfolio/status-draft").status_code == 403
    assert member_client.get(f"/orgs/{org_id}/projects/{project}/status-draft").status_code == 404
    _manager(pg_conn, project, member_user)
    assert member_client.get(f"/orgs/{org_id}/projects/{project}/status-draft").status_code == 200


def test_report_excludes_foreign_projects_when_given_mixed_ids(pg_conn, org_id):
    project = seed_project(pg_conn, org_id, "Atlas")
    other_org = str(pg_conn.execute("INSERT INTO orgs(name) VALUES ('Other') RETURNING id").fetchone()["id"])
    other = seed_project(pg_conn, other_org, "Foreign project")
    text = build_report(pg_conn, org_id, [project, other], title="Status")["text"]
    assert "ATLAS" in text and "FOREIGN PROJECT" not in text


def test_report_rechecks_risk_evidence_after_access_is_withdrawn(pg_conn, org_id, test_user):
    project = seed_project(pg_conn, org_id, "Atlas")
    message = pg_conn.execute(
        "INSERT INTO inbox_messages(org_id, source, body) VALUES (%s,'chat','Evidence') RETURNING id",
        (org_id,)).fetchone()["id"]
    pg_conn.execute(
        "INSERT INTO risk_register(project_id, risk_description, severity, evidence) VALUES (%s,%s,'high',%s)",
        (project, "Vendor date needs a decision", Jsonb([{"message_id": str(message)}])))
    assert "Vendor date needs a decision" in build_report(pg_conn, org_id, [project], title="Status")["text"]
    pg_conn.execute("UPDATE inbox_messages SET access_mode='revoked' WHERE id=%s", (message,))
    assert "Vendor date needs a decision" not in build_report(pg_conn, org_id, [project], title="Status")["text"]


def test_current_manager_assignment_takes_precedence_over_stakeholder_guess(pg_conn, org_id, test_user):
    from webapp.queries.projects import fetch_project_managers_batch
    project = seed_project(pg_conn, org_id, "Atlas")
    pg_conn.execute("INSERT INTO project_stakeholders(project_id,name,role) VALUES (%s,'Former PM','Project Manager')",
                    (project,))
    assert fetch_project_managers_batch(pg_conn, [project])[project] == ["Former PM"]
    _manager(pg_conn, project, test_user)
    assert fetch_project_managers_batch(pg_conn, [project])[project] == [test_user["email"]]
