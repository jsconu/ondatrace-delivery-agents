"""Today's single "Check for updates" (pmo_agents/today_scan.py) and its "Get set up" nudges
(pmo_agents/setup_nudges.py)."""

from pmo_agents import jira_import, setup_nudges, today_scan
from pmo_agents.connectors.tools import create_org_connector
from tests.fixtures.jira_fixtures import CREDS, SITE, FakeJiraSite, jira_issue, jira_project, use_fake_jira


def _keys(pg_conn, org_id, connected=1, automation=True):
    return [n.key.split("-")[0] for n in setup_nudges.setup_nudges(pg_conn, org_id, connected, automation)]


def test_today_has_one_scan_button_and_says_when_it_analyzes(client, org_id):
    page = client.get(f"/orgs/{org_id}/today").text
    assert "Check for updates" in page and "Next analysis at 5:00 pm" in page
    for old in ("Find project connections", "Check source conflicts", "Check due reviews", "data gap"):
        assert old not in page


def test_scan_now_runs_the_checks_records_the_scan_and_queues_syncs(client, pg_conn, org_id, monkeypatch):
    calls = []
    monkeypatch.setattr(today_scan, "run_checks", lambda conn, org, now=None: calls.append(org) or {"cross_project_findings": 0})
    project = pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'P', 'finalized') RETURNING id", (org_id,)).fetchone()["id"]
    create_org_connector(pg_conn, org_id, str(project), "fake_ppm", "ppm")

    response = client.post(f"/orgs/{org_id}/today/scan", follow_redirects=False)

    assert calls == [org_id] and "Scanned." in client.get(response.headers["location"]).text
    assert today_scan.last_scan(pg_conn, org_id) is not None
    assert pg_conn.execute("SELECT count(*) AS n FROM pending_connector_syncs").fetchone()["n"] == 1
    assert "Last checked" in client.get(f"/orgs/{org_id}/today").text


def test_a_brand_new_org_is_told_to_connect_something(pg_conn, org_id):
    assert _keys(pg_conn, org_id, connected=0) == ["connect"]


def test_jira_nudges_import_then_dates_then_people_and_talk(pg_conn, org_id, test_user, monkeypatch):
    use_fake_jira(monkeypatch, FakeJiraSite(
        [jira_project("API", "Platform API")],
        {"API": [jira_issue("API-1", "Token service"), jira_issue("API-2", "Docs")]},
    ))
    site_id = jira_import.connect_site(pg_conn, org_id, test_user["id"], SITE, CREDS["email"], CREDS["api_token"])
    assert _keys(pg_conn, org_id) == ["import", "connect"]          # import projects, then connect talk

    jira_import.import_projects(pg_conn, org_id, site_id, {"API": "create"}, test_user["id"])
    nudges = setup_nudges.setup_nudges(pg_conn, org_id, 1, True)
    dates = next(n for n in nudges if n.key.startswith("dates-"))
    assert "Jira project API (Platform API) has no dates" in dates.text and "milestone in the middle" in dates.text
    assert dates.href == f"{SITE}/browse/API" and dates.external
    assert [n.key.split("-")[0] for n in nudges] == ["dates", "owner", "connect"]


def test_mostly_undated_issues_get_a_softer_nudge_and_dated_ones_none(pg_conn, org_id, test_user, monkeypatch):
    fake = use_fake_jira(monkeypatch, FakeJiraSite(
        [jira_project("API", "Platform API")],
        {"API": [jira_issue("API-1", "a", due="2026-11-01"), jira_issue("API-2", "b"), jira_issue("API-3", "c")]},
    ))
    site_id = jira_import.connect_site(pg_conn, org_id, test_user["id"], SITE, CREDS["email"], CREDS["api_token"])
    jira_import.import_projects(pg_conn, org_id, site_id, {"API": "create"}, test_user["id"])
    [dates] = [n for n in setup_nudges.setup_nudges(pg_conn, org_id, 1, True) if n.key.startswith("dates-")]
    assert dates.text.startswith("Only 1 of 3 issues")


def test_automation_off_is_a_nudge(pg_conn, org_id):
    assert "automation" in _keys(pg_conn, org_id, automation=False)


def test_today_shows_three_nudges_and_folds_the_rest(client, pg_conn, org_id):
    for name in ("A", "B", "C", "D"):
        pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized')", (org_id, name))
    page = client.get(f"/orgs/{org_id}/today").text
    assert "Get set up" in page and "Show 2 more" in page    # connect + 4 owner nudges = 5


def test_a_manual_scan_is_recorded_apart_from_the_workers(client, pg_conn, org_id):
    client.post(f"/orgs/{org_id}/today/scan")
    names = [r["job_name"] for r in pg_conn.execute("SELECT job_name FROM job_runs WHERE org_id = %s", (org_id,)).fetchall()]
    assert names == [today_scan.MANUAL_JOB_NAME]


def test_a_project_level_connector_counts_as_connected(client, pg_conn, org_id):
    project = pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'P', 'finalized') RETURNING id", (org_id,)).fetchone()["id"]
    create_org_connector(pg_conn, org_id, str(project), "fake_ppm", "ppm")
    assert "1 connected" in client.get(f"/orgs/{org_id}/today").text


def test_with_tools_in_claude_nudges_point_to_claude_and_today_drops_connect_sources(
        client, pg_conn, org_id, test_user, monkeypatch):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "pilot_paused_features", ["direct_connectors"])
    keys = [n.key for n in setup_nudges.setup_nudges(pg_conn, org_id, 0, True, viewer_user_id=str(test_user["id"]))]
    assert "connect-claude" in keys
    assert not {"connect-first", "connect-own", "connect-talk", "connect-meetings"} & set(keys)
    page = client.get(f"/orgs/{org_id}/today").text
    for gone in ("Connect sources", "Manage sources", "nothing connected yet", "Connect a tool"):
        assert gone not in page, gone
    assert "Add Ondatrace in Claude" in page


def test_automation_page_drops_the_schedule_and_costs_when_claude_does_the_analysis(client, org_id, monkeypatch):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "server_ai_enabled", False)
    page = client.get(f"/orgs/{org_id}/automation").text
    for gone in ("How often Ondatrace analyzes", "a month", "AI usage", "Refresh", "analysis times above"):
        assert gone not in page, gone
    assert "Your Claude does the reading and analysis" in page and "Timezone" in page
    settings_page = client.get(f"/orgs/{org_id}/settings").text
    assert "Background checks" in settings_page and "what it costs" not in settings_page
