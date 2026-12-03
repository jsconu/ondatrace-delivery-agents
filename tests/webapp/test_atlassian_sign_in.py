"""One-click Jira: Connect -> Atlassian sign-in -> the project list (webapp/routes/jira_sites.py)."""

from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from pmo_agents import jira_import
from pmo_agents.config import settings
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.tools import fetch_connector_row
from tests.fixtures.jira_fixtures import FakeJiraSite, jira_issue, jira_project, use_fake_jira
from webapp.deps import get_atlassian_oauth_client
from webapp.main import app

CLOUD_ID = "1324a887-45db-1bf4-1e99-ef0ff456d421"


class FakeAtlassian:
    configured = True

    def __init__(self, sites=None):
        self.sites = sites if sites is not None else [{"cloud_id": CLOUD_ID, "url": "https://acme.atlassian.net", "name": "Acme"}]
        self.refreshed_with = []

    def build_authorize_url(self, state, redirect_uri):
        return f"https://auth.atlassian.com/authorize?state={state}&redirect_uri={redirect_uri}"

    def exchange_code(self, code, redirect_uri):
        if code != "good":
            raise ConnectorError("Atlassian turned down the sign-in. Connect Jira again.")
        return {"access_token": "access-1", "refresh_token": "refresh-1",
                "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}

    def refresh(self, refresh_token):
        self.refreshed_with.append(refresh_token)
        return {"access_token": "access-2", "refresh_token": "refresh-2",
                "expires_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}

    def jira_sites(self, access_token):
        return self.sites


@pytest.fixture()
def atlassian(monkeypatch):
    fake = FakeAtlassian()
    monkeypatch.setattr(settings, "atlassian_client_id", "cid")
    monkeypatch.setattr(settings, "atlassian_client_secret", "secret")
    app.dependency_overrides[get_atlassian_oauth_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_atlassian_oauth_client, None)


def _sign_in(client, org_id, code="good"):
    start = client.get(f"/orgs/{org_id}/sources/jira/connect", follow_redirects=False)
    assert start.status_code == 303 and start.headers["location"].startswith("https://auth.atlassian.com/authorize")
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    return client.get(f"/oauth/atlassian/callback?code={code}&state={state}", follow_redirects=False)


def test_connect_goes_straight_to_atlassian_and_lands_on_the_project_list(client, pg_conn, org_id, atlassian, monkeypatch):
    fake_site = use_fake_jira(monkeypatch, FakeJiraSite([jira_project("API", "Platform API")], {"API": [jira_issue("API-1", "x")]}))

    done = _sign_in(client, org_id)

    assert done.status_code == 303 and done.headers["location"].endswith("/import")
    page = client.get(done.headers["location"]).text
    assert "Platform API" in page
    assert all(url.startswith(f"https://api.atlassian.com/ex/jira/{CLOUD_ID}/") for _, url in fake_site.requests)
    [site] = jira_import.site_connections(pg_conn, org_id)
    creds = fetch_connector_row(pg_conn, org_id, site["id"])["credentials"]
    assert (creds["refresh_token"], creds["cloud_id"]) == ("refresh-1", CLOUD_ID)


def test_a_cancelled_sign_in_says_so_on_sources(client, org_id, atlassian):
    start = client.get(f"/orgs/{org_id}/sources/jira/connect", follow_redirects=False)
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]

    back = client.get(f"/oauth/atlassian/callback?error=access_denied&state={state}", follow_redirects=False)

    assert back.headers["location"].startswith(f"/orgs/{org_id}/sources?error=") and "cancelled" in back.headers["location"]


def test_a_reused_or_unknown_state_is_refused(client, org_id, atlassian):
    assert client.get("/oauth/atlassian/callback?code=good&state=made-up").status_code == 400


def test_without_sign_in_set_up_connect_shows_the_token_form(client, org_id, monkeypatch):
    monkeypatch.setattr(settings, "atlassian_client_id", None)
    page = client.get(f"/orgs/{org_id}/sources/jira/connect").text
    assert "API token" in page and "Sign in with Atlassian" not in page


def test_an_expiring_sign_in_is_refreshed_and_saved_once(client, pg_conn, org_id, atlassian, monkeypatch):
    use_fake_jira(monkeypatch, FakeJiraSite([jira_project("API", "Platform API")]))
    _sign_in(client, org_id)
    [site] = jira_import.site_connections(pg_conn, org_id)
    from pmo_agents.connectors.tools import _jsonb
    from pmo_agents.encryption import encrypt_credentials_dict
    stale = {**fetch_connector_row(pg_conn, org_id, site["id"])["credentials"],
             "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat()}
    pg_conn.execute("UPDATE org_connectors SET credentials = %s WHERE id = %s", (_jsonb(encrypt_credentials_dict(stale)), site["id"]))
    monkeypatch.setattr(pg_conn, "commit", lambda: None)

    creds = jira_import.site_credentials(pg_conn, org_id, site["id"], atlassian, connect=lambda: nullcontext(pg_conn))
    again = jira_import.site_credentials(pg_conn, org_id, site["id"], atlassian, connect=lambda: nullcontext(pg_conn))

    assert creds["access_token"] == again["access_token"] == "access-2"
    assert atlassian.refreshed_with == ["refresh-1"]          # the new refresh token was saved and reused
    assert fetch_connector_row(pg_conn, org_id, site["id"])["credentials"]["refresh_token"] == "refresh-2"
