"""Sources -> Connect Jira -> pick projects -> Import selected (webapp/routes/jira_sites.py)."""

from pmo_agents import jira_import
from tests.fixtures.jira_fixtures import CREDS, SITE, FakeJiraSite, jira_issue, jira_project, use_fake_jira


def _connect(client, org_id):
    return client.post(
        f"/orgs/{org_id}/sources/jira/connect",
        data={"site_url": SITE, "email": CREDS["email"], "api_token": CREDS["api_token"]}, follow_redirects=False,
    )


def test_an_owner_connects_jira_picks_projects_and_imports_them(client, pg_conn, org_id, monkeypatch):
    use_fake_jira(monkeypatch, FakeJiraSite(
        [jira_project("API", "Platform API v3", updated="2026-10-01T09:00:00.000+0000"),
         jira_project("OLD", "Old intranet", updated="2024-01-01T09:00:00.000+0000")],
        {"API": [jira_issue("API-1", "Token service"), jira_issue("API-2", "Docs")]},
    ))

    response = _connect(client, org_id)
    assert response.status_code == 303 and response.headers["location"].endswith("/import")
    page = client.get(response.headers["location"]).text
    assert "Platform API v3" in page and "Old intranet" in page and "Import selected" in page

    done = client.post(response.headers["location"], data={"action_API": "create", "action_OLD": "skip"}, follow_redirects=False)
    assert "Imported%201%20Jira%20project%20with%202%20issues" in done.headers["location"]
    projects = client.get(done.headers["location"]).text
    assert "Platform API v3" in projects and "Imported 1 Jira project" in projects

    sources = client.get(f"/orgs/{org_id}/sources").text
    assert "acme.atlassian.net" in sources and "Import projects" in sources


def test_only_owners_can_connect_a_jira_site(member_client, org_id):
    assert member_client.get(f"/orgs/{org_id}/sources/jira/connect", follow_redirects=False).status_code in (303, 403)


def test_today_asks_the_owner_about_new_jira_projects(client, pg_conn, org_id, test_user, monkeypatch):
    fake = use_fake_jira(monkeypatch, FakeJiraSite([jira_project("API", "Platform API")], {"API": []}))
    site_id = jira_import.connect_site(pg_conn, org_id, test_user["id"], SITE, CREDS["email"], CREDS["api_token"])
    jira_import.import_projects(pg_conn, org_id, site_id, {"API": "create"}, test_user["id"])
    assert "new project in Jira" not in client.get(f"/orgs/{org_id}/today").text

    fake.projects.append(jira_project("MOB", "Mobile app", updated="2026-10-05T09:00:00.000+0000"))
    from datetime import datetime, timezone
    jira_import.find_new_projects(pg_conn, org_id, site_id, now=datetime(2026, 10, 6, tzinfo=timezone.utc))

    today = client.get(f"/orgs/{org_id}/today").text
    assert "1 new project in Jira" in today and "(MOB)" in today and f"/sources/jira/{site_id}/import" in today


def test_a_failed_connect_keeps_the_address_and_email_and_shows_one_error(client, org_id, monkeypatch):
    use_fake_jira(monkeypatch, FakeJiraSite([], refuse=True))

    response = client.post(
        f"/orgs/{org_id}/sources/jira/connect",
        data={"site_url": SITE, "email": CREDS["email"], "api_token": "wrong"}, follow_redirects=False,
    )

    page = response.text
    assert response.status_code == 200 and page.count("turned down the sign-in") == 1
    assert f'value="{SITE}"' in page and f'value="{CREDS["email"]}"' in page and "wrong" not in page


def test_a_broken_encryption_key_shows_a_plain_message_not_the_internal_error(client, org_id, monkeypatch):
    from pmo_agents.config import settings

    use_fake_jira(monkeypatch, FakeJiraSite([jira_project("API", "Platform API")]))
    monkeypatch.setattr(settings, "encryption_key", "too-short")

    page = _connect(client, org_id).text

    assert "can&#39;t save connections right now" in page or "can't save connections right now" in page
    assert "Fernet" not in page


def test_a_connected_jira_site_counts_as_a_connected_source_on_today_and_sources(client, pg_conn, org_id, test_user, monkeypatch):
    use_fake_jira(monkeypatch, FakeJiraSite([jira_project("API", "Platform API")]))
    jira_import.connect_site(pg_conn, org_id, test_user["id"], SITE, CREDS["email"], CREDS["api_token"])

    assert "1 connected" in client.get(f"/orgs/{org_id}/sources").text
    today = client.get(f"/orgs/{org_id}/today").text
    assert "1 connected" in today and "nothing connected yet" not in today
