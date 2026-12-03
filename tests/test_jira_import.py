"""Connecting a whole Jira site and importing the projects a person picks (pmo_agents/jira_import.py)."""

from datetime import datetime, timezone

import pytest

from pmo_agents import jira_import
from pmo_agents.connectors.errors import ConnectorError
from tests.fixtures.jira_fixtures import CREDS, SITE, FakeJiraSite, jira_issue, jira_project, use_fake_jira
from tests.fixtures.portfolio_fixtures import seed_project

NOW = datetime(2026, 10, 6, tzinfo=timezone.utc)


@pytest.fixture()
def user_id(pg_conn, org_id):
    row = pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('o@acme.example', 'x') RETURNING id").fetchone()
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (row["id"], org_id))
    return str(row["id"])


def _site(monkeypatch, projects, issues=None, refuse=False):
    return use_fake_jira(monkeypatch, FakeJiraSite(projects, issues, refuse))


def _connect(pg_conn, org_id, user_id):
    return jira_import.connect_site(pg_conn, org_id, user_id, SITE, CREDS["email"], CREDS["api_token"])


def test_a_refused_token_saves_no_connection(pg_conn, org_id, user_id, monkeypatch):
    _site(monkeypatch, [], refuse=True)
    with pytest.raises(ConnectorError, match="turned down"):
        _connect(pg_conn, org_id, user_id)
    assert jira_import.site_connections(pg_conn, org_id) == []


def test_the_import_list_ticks_active_projects_and_offers_links_to_existing_ones(pg_conn, org_id, user_id, monkeypatch):
    existing = seed_project(pg_conn, org_id, "Portal 2.0")
    _site(monkeypatch, [
        jira_project("PORT", "Portal 2.0"),
        jira_project("API", "Platform API v3"),
        jira_project("OLD", "Old intranet", updated="2025-01-02T10:00:00.000+0000"),
        jira_project("EMPTY", "Sandbox", issues=0),
        jira_project("ARC", "Archived", archived=True),
    ])
    site_id = _connect(pg_conn, org_id, user_id)

    offer = jira_import.import_choices(pg_conn, org_id, site_id, now=NOW)

    defaults = {c["project"].key: c["default"] for c in offer["choices"]}
    assert defaults == {"PORT": f"link:{existing}", "API": "create", "OLD": "skip", "EMPTY": "skip"}
    assert offer["new_count"] == 2


def test_importing_creates_ready_projects_with_their_issues(pg_conn, org_id, user_id, monkeypatch):
    existing = seed_project(pg_conn, org_id, "Portal 2.0")
    _site(monkeypatch, [jira_project("PORT", "Portal 2.0"), jira_project("API", "Platform API v3", description="New auth layer")], {
        "PORT": [jira_issue("PORT-1", "SSO login", due="2026-10-20")],
        "API": [jira_issue("API-1", "Token service", "In Progress", "indeterminate"), jira_issue("API-2", "Docs", assignee=None)],
    })
    site_id = _connect(pg_conn, org_id, user_id)

    result = jira_import.import_projects(
        pg_conn, org_id, site_id, {"PORT": f"link:{existing}", "API": "create"}, user_id,
    )

    assert result["failed"] == [] and {d["key"]: d["issues"] for d in result["imported"]} == {"PORT": 1, "API": 2}
    api = next(d for d in result["imported"] if d["key"] == "API")
    project = pg_conn.execute("SELECT * FROM projects WHERE id = %s", (api["project_id"],)).fetchone()
    assert (project["project_name"], project["status"], project["problem_statement"]) == ("Platform API v3", "finalized", "New auth layer")
    assert project["intake_confidence"]["sponsor"] == "unconfirmed"
    assert project["plan_home"].startswith("connector:")
    tasks = pg_conn.execute("SELECT count(*) AS n FROM tasks WHERE project_id = %s", (api["project_id"],)).fetchone()["n"]
    assert tasks == 2
    connector = pg_conn.execute(
        "SELECT config, category FROM org_connectors WHERE project_id = %s", (existing,)
    ).fetchone()
    assert connector["category"] == "ppm" and connector["config"]["site_connector_id"] == site_id

    again = jira_import.import_choices(pg_conn, org_id, site_id, now=NOW)
    assert all(c["imported_as"] for c in again["choices"])          # nothing is offered twice


def test_one_failing_project_does_not_undo_the_others(pg_conn, org_id, user_id, monkeypatch):
    _site(monkeypatch, [jira_project("API", "Platform API"), jira_project("GONE", "Gone")], {"API": [jira_issue("API-1", "x")]})
    site_id = _connect(pg_conn, org_id, user_id)

    result = jira_import.import_projects(pg_conn, org_id, site_id, {"API": "create", "GONE": "create"}, user_id)

    assert [d["key"] for d in result["imported"]] == ["API"]
    assert [f["key"] for f in result["failed"]] == ["GONE"]
    assert pg_conn.execute("SELECT count(*) AS n FROM projects WHERE org_id = %s AND project_name = 'Gone'", (org_id,)).fetchone()["n"] == 0


def test_skipped_projects_are_not_suggested_again_but_new_ones_are(pg_conn, org_id, user_id, monkeypatch):
    fake = _site(monkeypatch, [jira_project("API", "Platform API")])
    site_id = _connect(pg_conn, org_id, user_id)
    jira_import.import_projects(pg_conn, org_id, site_id, {"API": "skip"}, user_id)

    assert jira_import.find_new_projects(pg_conn, org_id, site_id, now=NOW) == []

    fake.projects.append(jira_project("MOB", "Mobile app"))
    assert jira_import.find_new_projects(pg_conn, org_id, site_id, now=NOW) == ["MOB"]


def test_reconnecting_replaces_the_token_and_disconnecting_keeps_projects(pg_conn, org_id, user_id, monkeypatch):
    from pmo_agents.connectors.tools import fetch_connector_row

    _site(monkeypatch, [jira_project("API", "Platform API")], {"API": []})
    site_id = _connect(pg_conn, org_id, user_id)
    jira_import.import_projects(pg_conn, org_id, site_id, {"API": "create"}, user_id)

    again = jira_import.connect_site(pg_conn, org_id, user_id, SITE + "/", CREDS["email"], "new-token")

    assert again == site_id
    assert fetch_connector_row(pg_conn, org_id, site_id)["credentials"]["api_token"] == "new-token"
    child = pg_conn.execute("SELECT id FROM org_connectors WHERE config->>'site_connector_id' = %s", (site_id,)).fetchone()
    assert fetch_connector_row(pg_conn, org_id, str(child["id"]))["credentials"] == {}   # read from the site

    jira_import.disconnect_site(pg_conn, org_id, site_id)
    assert pg_conn.execute("SELECT count(*) AS n FROM org_connectors WHERE org_id = %s", (org_id,)).fetchone()["n"] == 0
    assert pg_conn.execute("SELECT count(*) AS n FROM projects WHERE project_name = 'Platform API'").fetchone()["n"] == 1


def test_sites_from_one_sign_in_are_refreshed_together(pg_conn, org_id, user_id, monkeypatch):
    """Atlassian voids a refresh token once used: refreshing one site must update its siblings."""
    from contextlib import nullcontext
    from datetime import timedelta

    from pmo_agents.connectors.tools import fetch_connector_row

    class Atlassian:
        def __init__(self):
            self.used = []

        def refresh(self, token):
            self.used.append(token)
            return {"access_token": "a2", "refresh_token": "r2",
                    "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}

    stale = {"access_token": "a1", "refresh_token": "r1",
             "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()}
    ids = jira_import.connect_signed_in_sites(pg_conn, org_id, user_id, [
        {"cloud_id": "1324a887-45db-1bf4-1e99-ef0ff456d421", "url": "https://acme.atlassian.net", "name": "Acme"},
        {"cloud_id": "2324a887-45db-1bf4-1e99-ef0ff456d421", "url": "https://acme-dev.atlassian.net", "name": "Dev"},
    ], stale)
    monkeypatch.setattr(pg_conn, "commit", lambda: None)
    atlassian = Atlassian()

    jira_import.site_credentials(pg_conn, org_id, ids[0], atlassian, connect=lambda: nullcontext(pg_conn))
    jira_import.site_credentials(pg_conn, org_id, ids[1], atlassian, connect=lambda: nullcontext(pg_conn))

    assert atlassian.used == ["r1"]                                   # one refresh served both sites
    for site_id, cloud in zip(ids, ("1324", "2324")):
        creds = fetch_connector_row(pg_conn, org_id, site_id)["credentials"]
        assert creds["refresh_token"] == "r2" and creds["cloud_id"].startswith(cloud)   # each keeps its own site


def test_a_disabled_site_is_not_listed(pg_conn, org_id, user_id, monkeypatch):
    _site(monkeypatch, [jira_project("API", "Platform API")])
    site_id = _connect(pg_conn, org_id, user_id)
    pg_conn.execute("UPDATE org_connectors SET enabled = false WHERE id = %s", (site_id,))
    assert jira_import.site_connections(pg_conn, org_id) == []
