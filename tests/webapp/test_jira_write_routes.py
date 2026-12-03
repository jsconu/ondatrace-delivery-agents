"""Today approvals that update Jira: the owner's switch, a member's own Atlassian sign-in, Accept with
"Also update in Jira", the note and Undo, and the view-only note."""

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from pmo_agents import jira_import, write_back
from pmo_agents.config import settings
from pmo_agents.connectors.tools import create_org_connector
from tests.fixtures.jira_fixtures import use_fake_jira
from tests.test_jira_write_back import CLOUD, SITE, TOKENS, FakeJiraIssues
from tests.webapp.test_atlassian_sign_in import FakeAtlassian
from webapp.deps import get_atlassian_oauth_client
from webapp.main import app


@pytest.fixture()
def jira(monkeypatch):
    fake = FakeJiraIssues()

    class _Site:
        transport = httpx.MockTransport(fake.handler)

    use_fake_jira(monkeypatch, _Site)
    return fake


@pytest.fixture()
def proposal(pg_conn, org_id):
    project = str(pg_conn.execute("INSERT INTO projects (org_id, project_name, status) VALUES (%s, 'Portal', 'finalized') RETURNING id", (org_id,)).fetchone()["id"])
    connector = create_org_connector(pg_conn, org_id, project, jira_import.PROJECT_TYPE, "ppm",
                                     config={"site_url": SITE, "project_key": "PLAT"}, credentials={"email": "x@y.z", "api_token": "t"})
    task = str(pg_conn.execute(
        "INSERT INTO tasks (project_id, title, owner, status, due_date, external_id, external_source) "
        "VALUES (%s, 'SSO login', 'Ana', 'in_progress', '2026-10-20', 'PLAT-12', %s) RETURNING id", (project, connector),
    ).fetchone()["id"])
    return str(pg_conn.execute(
        "INSERT INTO state_change_proposals (org_id, project_id, target_type, target_id, field_name, proposed_value, "
        "current_value, rationale, status, proposed_by) VALUES (%s, %s, 'task', %s, 'due_date', %s::jsonb, %s::jsonb, "
        "'The ticket slipped.', 'open', 'test') RETURNING id",
        (org_id, project, task, json.dumps("2026-11-03"), json.dumps("2026-10-20")),
    ).fetchone()["id"])


def _mine(pg_conn, org_id, user_id):
    jira_import.connect_personal(pg_conn, org_id, user_id, [{"cloud_id": CLOUD, "url": SITE, "name": "Acme"}], TOKENS)


def test_the_owner_turns_jira_updates_on_from_sources(client, pg_conn, org_id):
    client.post(f"/orgs/{org_id}/sources/jira/write-back", data={"enabled": "on"})
    assert write_back.write_back_enabled(pg_conn, org_id, "jira")
    client.post(f"/orgs/{org_id}/sources/jira/write-back", data={"enabled": "off"})
    assert not write_back.write_back_enabled(pg_conn, org_id, "jira")


def test_a_member_connects_their_own_jira_account_with_write_access(client, pg_conn, org_id, test_user, monkeypatch):
    fake = FakeAtlassian([{"cloud_id": CLOUD, "url": SITE, "name": "Acme"}])
    monkeypatch.setattr(settings, "atlassian_client_id", "cid")
    monkeypatch.setattr(settings, "atlassian_client_secret", "secret")
    asked = []
    fake.build_authorize_url = lambda state, redirect, scopes="": asked.append(scopes) or f"https://auth.atlassian.com/authorize?state={state}"
    app.dependency_overrides[get_atlassian_oauth_client] = lambda: fake
    try:
        start = client.get(f"/orgs/{org_id}/sources/jira/connect-mine", follow_redirects=False)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        done = client.get(f"/oauth/atlassian/callback?code=good&state={state}", follow_redirects=False)
    finally:
        app.dependency_overrides.pop(get_atlassian_oauth_client, None)

    assert "write:jira-work" in asked[0] and "/today?notice=" in done.headers["location"]
    mine = jira_import.personal_connection(pg_conn, org_id, test_user["id"], SITE)
    assert mine["config"]["owner_user_id"] == test_user["id"]
    assert jira_import.site_connections(pg_conn, org_id) == []        # not an org site connection


def test_accepting_with_update_jira_changes_jira_and_offers_undo(client, pg_conn, org_id, test_user, proposal, jira):
    write_back.set_write_back(pg_conn, org_id, "jira", True)
    _mine(pg_conn, org_id, test_user["id"])

    done = client.post(f"/orgs/{org_id}/attention/proposals/{proposal}/review",
                       data={"status": "accepted", "update_tool": "1"}, follow_redirects=False)

    assert "/today?sent=" in done.headers["location"] and jira.fields["duedate"] == "2026-11-03"
    today = client.get(done.headers["location"]).text
    assert "updated PLAT-12 in Jira" in today and "Undo in Jira" in today
    change_id = done.headers["location"].split("sent=")[1]
    undone = client.post(f"/orgs/{org_id}/tool-changes/{change_id}/undo", follow_redirects=False)
    assert "Undone%20in%20Jira" in undone.headers["location"] and jira.fields["duedate"] == "2026-10-20"


def test_accepting_without_the_box_leaves_jira_alone(client, pg_conn, org_id, test_user, proposal, jira):
    write_back.set_write_back(pg_conn, org_id, "jira", True)
    _mine(pg_conn, org_id, test_user["id"])
    client.post(f"/orgs/{org_id}/attention/proposals/{proposal}/review", data={"status": "accepted"})
    assert jira.writes == [] and jira.fields["duedate"] == "2026-10-20"


def test_a_view_only_account_sees_why_on_the_card(client, pg_conn, org_id, test_user, proposal, jira):
    write_back.set_write_back(pg_conn, org_id, "jira", True)
    _mine(pg_conn, org_id, test_user["id"])
    jira.permissions = set()

    page = client.get(f"/orgs/{org_id}/today/items/proposal/{proposal}").text

    assert "can view PLAT-12 but can&#39;t change it" in page or "can view PLAT-12 but can't change it" in page
    assert 'name="update_tool"' not in page
