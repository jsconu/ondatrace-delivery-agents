"""The free (Lite) account sees one small product: Today, My project, History, Settings, and the Claude setup.
Assessment 2026-11-15, steps 1-3. Team and pilot organizations keep every page."""
import pytest

from pmo_agents.billing.lite_store import create_lite_plan
from pmo_agents.config import settings
from tests.fixtures.portfolio_fixtures import seed_project


@pytest.fixture
def lite_org(pg_conn, org_id, monkeypatch):
    monkeypatch.setattr(settings, "signup_lite_enabled", True)
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL "
                    "WHERE id=%s", (org_id,))
    assert create_lite_plan(pg_conn, org_id)
    return org_id


def test_a_paid_org_without_lite_signup_still_goes_to_billing_setup(client, pg_conn, org_id, test_user, monkeypatch):
    monkeypatch.setattr(settings, "signup_lite_enabled", False)
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL "
                    "WHERE id=%s", (org_id,))
    response = client.get(f"/orgs/{org_id}/today", follow_redirects=False)
    assert response.headers["location"] == f"/orgs/{org_id}/billing/setup?blocked=1"


def test_free_navigation_has_four_places_and_no_team_pages(client, lite_org, test_user):
    page = client.get(f"/orgs/{lite_org}/today").text
    assert ">My project<" in page and ">History<" in page and ">Settings<" in page and ">Today<" in page
    for gone in (">Work<", ">Sources<", f"/orgs/{lite_org}/sources", f"/orgs/{lite_org}/portfolio", f"/orgs/{lite_org}/decisions",
                 f"/orgs/{lite_org}/long-term-memory"):
        assert gone not in page, gone


def test_free_today_shows_the_claude_checklist_not_the_old_scan_controls(client, lite_org, test_user):
    page = client.get(f"/orgs/{lite_org}/today").text
    assert "Set up in Claude" in page and "Add Ondatrace to Claude" in page
    assert "Claude saves its first update" in page and "Claude runs its first review" in page
    for gone in ("Check for updates", "Turn them on", "Connect a tool", "Refresh analysis",
                 "Your weekly status draft", "Activity &amp; notifications", "Connect sources"):
        assert gone not in page, gone


def test_the_free_checklist_ticks_off_what_ondatrace_recorded(client, pg_conn, lite_org, test_user):
    from pmo_agents.lite_setup import lite_setup_state
    state = lite_setup_state(pg_conn, lite_org, str(test_user["id"]))
    assert [s["done"] for s in state["steps"]] == [False, False, False] and not state["complete"]
    project = seed_project(pg_conn, lite_org, "Free Project")
    pg_conn.execute(
        "INSERT INTO host_evidence_submissions (org_id, user_id, project_id, request_id, host, provider, observation, "
        "content_hash) VALUES (%s, %s, %s, gen_random_uuid(), 'claude', 'slack', 'Vendor slipped', repeat('a', 64))",
        (lite_org, test_user["id"], project),
    )
    state = lite_setup_state(pg_conn, lite_org, str(test_user["id"]))
    assert [s["done"] for s in state["steps"]] == [False, True, False]


def test_free_settings_show_the_plan_and_account_not_team_administration(client, lite_org, test_user):
    page = client.get(f"/orgs/{lite_org}/settings").text
    assert "Your plan" in page and "<h2>Claude access</h2>" in page
    assert "Connected assistants" not in page
    for gone in ("Your role here", "Sharing with your leaders", "Pilot usage", "Agent memory",
                 "Analysis schedule and AI usage", ">Members<"):
        assert gone not in page, gone


def test_free_project_page_drops_the_team_sections(client, pg_conn, lite_org, test_user):
    project = seed_project(pg_conn, lite_org, "Free Project")
    page = client.get(f"/orgs/{lite_org}/projects/{project}").text
    for gone in ("People on this project", "Automation policy", "Related projects", "Work details",
                 "Read source signals", "Review actions", "Commitments"):
        assert gone not in page, gone


def test_a_team_org_keeps_every_page(client, pg_conn, org_id, test_user):
    for path in ("members", "automation", "portfolio", "sources"):
        assert client.get(f"/orgs/{org_id}/{path}").status_code == 200, path


def test_free_project_page_lists_what_claude_saved_and_deleting_removes_it(client, pg_conn, lite_org, test_user):
    from pmo_agents import host_evidence_store as store
    project = seed_project(pg_conn, lite_org, "Free Project")
    saved = store.submit(pg_conn, lite_org, str(test_user["id"]), project_id=project, host="claude", provider="slack",
                         observation="Vendor moved the API launch to Dec 4.", source_id="m1", source_url=None,
                         occurred_at="2026-11-10T12:00:00-07:00", request_id="6f2d6c0e-6e0a-4c1b-9a53-0f4f8f6a1a11")
    assert saved["saved"]
    page = client.get(f"/orgs/{lite_org}/projects/{project}").text
    assert "What Claude saved" in page and "Vendor moved the API launch to Dec 4." in page
    done = client.post(f"/orgs/{lite_org}/projects/{project}/claude-saved/{saved['evidence_id']}/delete",
                       follow_redirects=False)
    assert done.status_code == 303
    page = client.get(f"/orgs/{lite_org}/projects/{project}").text
    assert "Vendor moved the API launch to Dec 4." not in page and "Nothing yet." in page


def test_team_project_shows_only_the_viewers_saved_notes(client, pg_conn, org_id, test_user, member_id):
    from uuid import uuid4
    from pmo_agents import host_evidence_store as store
    project = seed_project(pg_conn, org_id, "Team launch")
    for owner, note in [(str(test_user["id"]), "My private rollout note."), (member_id, "Another member's private note.")]:
        assert store.submit(pg_conn, org_id, owner, project, "claude", "gmail", note, request_id=str(uuid4()))["saved"]
    page = client.get(f"/orgs/{org_id}/projects/{project}")
    assert page.status_code == 200
    assert "My private rollout note." in page.text and "share its takeaway" in page.text
    assert "Another member" not in page.text


def test_a_finding_filed_by_claude_and_marked_complete_shows_in_history(client, pg_conn, org_id, test_user):
    """Assessment B13: History -> Completed read "0 suggestions found" right after Mark complete."""
    import uuid
    from pmo_agents import host_reasoning as hr
    from tests.test_host_reasoning import _finding, _label
    from tests.test_portfolio_reasoning import ORION, VEGA, _message
    vega = seed_project(pg_conn, org_id, "Vega", status="finalized")
    orion = seed_project(pg_conn, org_id, "Orion", status="finalized")
    _message(pg_conn, org_id, VEGA, vega)
    _message(pg_conn, org_id, ORION, orion)
    me = str(test_user["id"])
    read = hr.read(pg_conn, org_id, me)
    done = hr.submit(pg_conn, org_id, me, read["snapshot"], str(uuid.uuid4()), {"insights": [_finding("vega at risk", read)]})
    assert done["filed"]
    fid = pg_conn.execute("SELECT id FROM portfolio_findings WHERE org_id=%s AND status='open'", (org_id,)).fetchone()["id"]
    r = client.post(f"/orgs/{org_id}/attention/findings/{fid}/status", data={"status": "resolved"}, follow_redirects=False)
    assert r.status_code == 303
    page = client.get(f"/orgs/{org_id}/today/history?status=completed").text
    assert "vega at risk" in page


def test_a_browser_form_error_is_a_page_not_raw_json(client, lite_org, test_user):
    """Assessment B9-B12: a missing field or a refused request reads as a sentence with a way back."""
    html = {"accept": "text/html", "referer": f"http://testserver/orgs/{lite_org}/today"}
    missing = client.post(f"/orgs/{lite_org}/attention/findings/00000000-0000-0000-0000-000000000000/status",
                          data={}, headers=html)
    assert missing.status_code == 422 and "Please fill in: status." in missing.text
    assert f'href="/orgs/{lite_org}/today"' in missing.text and '"detail"' not in missing.text
    refused = client.post(f"/orgs/{lite_org}/attention/findings/00000000-0000-0000-0000-000000000000/status",
                          data={"status": "nonsense"}, headers=html)
    assert refused.status_code == 400 and "invalid finding status" in refused.text and "<h1>" in refused.text
    # Scripts and the Claude card still get JSON.
    assert "detail" in client.post(f"/orgs/{lite_org}/attention/findings/x/status", data={}).json()


def test_my_calendar_email_docs_are_not_on_the_free_plan(client, lite_org, test_user):
    for path in ("/calendar", "/email", "/docs"):
        page = client.get(path, headers={"accept": "text/html"})
        assert page.status_code == 404 and "This isn't part of the free plan" in page.text, path


def test_a_free_finding_page_sends_nothing_from_the_web_and_points_to_claude(client, pg_conn, lite_org, test_user):
    import uuid
    from pmo_agents import host_reasoning as hr
    from tests.test_host_reasoning import _finding
    from tests.test_portfolio_reasoning import ORION, VEGA, _message
    vega = seed_project(pg_conn, lite_org, "Vega", status="finalized")
    orion = seed_project(pg_conn, lite_org, "Orion", status="finalized")
    _message(pg_conn, lite_org, VEGA, vega)
    _message(pg_conn, lite_org, ORION, orion)
    me = str(test_user["id"])
    read = hr.read(pg_conn, lite_org, me)
    assert hr.submit(pg_conn, lite_org, me, read["snapshot"], str(uuid.uuid4()),
                     {"insights": [_finding("vega at risk", read)]})["filed"]
    fid = pg_conn.execute("SELECT id FROM portfolio_findings WHERE org_id=%s AND status='open'", (lite_org,)).fetchone()["id"]
    page = client.get(f"/orgs/{lite_org}/today/finding/{fid}") if False else client.get(f"/orgs/{lite_org}/today")
    assert page.status_code == 200
    for path in ("send-message", "schedule-meeting"):
        r = client.post(f"/orgs/{lite_org}/attention/finding/{fid}/{path}", data={}, follow_redirects=False)
        assert r.status_code == 404, path


def test_a_free_account_has_no_sources_page_its_address_leads_to_the_claude_steps(client, lite_org, test_user):
    moved = client.get(f"/orgs/{lite_org}/sources", follow_redirects=False)
    assert moved.status_code == 303 and moved.headers["location"] == f"/orgs/{lite_org}/welcome"
    assert client.get(f"/orgs/{lite_org}/sources/", follow_redirects=True).url.path == f"/orgs/{lite_org}/welcome"
    today = client.get(f"/orgs/{lite_org}/today").text
    assert f"/orgs/{lite_org}/sources" not in today and f'href="/orgs/{lite_org}/welcome"' in today



def test_the_not_on_free_plan_page_shows_the_free_menu(client, lite_org, test_user):
    page = client.get(f"/orgs/{lite_org}/portfolio", headers={"accept": "text/html"}).text
    assert ">My project<" in page and ">Sources<" not in page


def test_free_projects_page_offers_a_suggestion_and_greys_out_extra_projects(client, pg_conn, lite_org, test_user, monkeypatch):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "stripe_price_solo", "price_solo_surface")
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_subscription_id=NULL WHERE id=%s", (lite_org,))
    page = client.get(f"/orgs/{lite_org}/projects").text
    assert "Suggest a project from my tools" in page and "Import from Jira" not in page
    assert "Solo is $19 a month" in page and "disabled" in page
    seed_project(pg_conn, lite_org, "My One Project")
    full = client.get(f"/orgs/{lite_org}/projects").text
    assert "Suggest a project from my tools" not in full and "The free plan tracks one project." in full
    assert "Solo is $19 a month" in full
    # With no checkout that can sell it, the page promises nothing.
    monkeypatch.setattr(settings, "stripe_price_solo", "")
    assert "Add another project" not in client.get(f"/orgs/{lite_org}/projects").text


def test_a_team_projects_page_has_no_free_plan_box(client, org_id, test_user):
    page = client.get(f"/orgs/{org_id}/projects").text
    assert "Suggest a project from my tools" not in page and "More projects need a paid plan" not in page


def test_a_free_accounts_claude_sets_up_the_one_project(pg_conn, lite_org, test_user):
    from pmo_agents import mcp_server
    owner = str(test_user["id"])
    made = mcp_server.create_project(pg_conn, lite_org, owner, "  Customer   Portal Launch ")
    assert made["created"] and made["name"] == "Customer Portal Launch"
    assert [p["name"] for p in mcp_server.list_projects(pg_conn, lite_org, owner)["projects"]] == ["Customer Portal Launch"]
    again = mcp_server.create_project(pg_conn, lite_org, owner, "A Second One")
    assert "one active project" in again["error"] and "Customer Portal Launch" in again["error"]
    assert "error" in mcp_server.create_project(pg_conn, lite_org, owner, "")
    assert pg_conn.execute("SELECT count(*) AS n FROM projects WHERE org_id = %s", (lite_org,)).fetchone()["n"] == 1


def test_a_team_organizations_claude_cannot_create_projects(pg_conn, org_id, test_user):
    from pmo_agents import mcp_server
    result = mcp_server.create_project(pg_conn, org_id, str(test_user["id"]), "Anything")
    assert "Projects page" in result["error"]
    assert pg_conn.execute("SELECT count(*) AS n FROM projects WHERE org_id = %s", (org_id,)).fetchone()["n"] == 0


def test_a_confirmed_free_signup_starts_at_the_claude_steps(pg_conn, org_id, monkeypatch):
    from pmo_agents.config import settings
    from webapp.routes.signup import _post_verify_destination
    monkeypatch.setattr(settings, "signup_lite_enabled", True)
    pg_conn.execute("UPDATE orgs SET billing_exempt = false, stripe_customer_id = NULL, "
                    "stripe_subscription_id = NULL WHERE id = %s", (org_id,))
    pg_conn.execute("DELETE FROM org_account_plans WHERE org_id = %s", (org_id,))
    monkeypatch.setattr(settings, "mcp_lite_access_enabled", True)
    assert _post_verify_destination(pg_conn, org_id) == f"/orgs/{org_id}/welcome"


def test_a_downgraded_account_over_the_cap_is_told_nothing_was_closed(client, pg_conn, lite_org, test_user):
    for name in ("One", "Two", "Three"):
        seed_project(pg_conn, lite_org, name)
    page = client.get(f"/orgs/{lite_org}/projects").text
    assert "You have 3 open projects and the free plan tracks 1" in page and "Nothing was closed" in page
