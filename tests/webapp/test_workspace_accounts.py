"""Your accounts: one Google Workspace / Microsoft 365 sign-in connects mail, calendar and docs together
(pmo_agents/workspace_accounts.py, webapp/routes/accounts.py)."""

import os
from datetime import datetime, timedelta, timezone
from unittest import mock
from urllib.parse import parse_qs, urlsplit

import pytest

from pmo_agents import workspace_accounts
from pmo_agents.config import Settings
from webapp.deps import get_workspace_accounts
from webapp.main import app


class FakeAccounts:
    def __init__(self, configured=True):
        self._configured = configured
        self.asked = []

    def configured(self, provider):
        return self._configured

    def build_authorize_url(self, provider, state, redirect_uri):
        self.asked.append((provider, redirect_uri))
        return f"https://provider.example/authorize?state={state}"

    def exchange(self, provider, code, redirect_uri):
        if code != "good":
            raise workspace_accounts.AccountSignInError("Google Workspace turned down the sign-in. Try Connect again.")
        return {"access_token": "a", "refresh_token": "r", "expires_in": 3600}

    def account_email(self, provider, access_token):
        return "ana@acme.example"

    def list_mail_labels(self, provider, access_token):
        if provider == "microsoft":
            return [{"id": "other", "name": "Other", "kind": "tab"}]
        return [{"id": i, "name": n, "kind": "tab"} for i, n in workspace_accounts.GMAIL_TABS] + [
            {"id": "Label_1", "name": "Family", "kind": "label"}]


@pytest.fixture()
def accounts():
    fake = FakeAccounts()
    app.dependency_overrides[get_workspace_accounts] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_workspace_accounts, None)


def _sign_in(client, provider, code="good"):
    start = client.get(f"/account/connect/{provider}", follow_redirects=False)
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    return client.get(f"/oauth/account/{provider}/callback?code={code}&state={state}", follow_redirects=False)


@pytest.mark.parametrize("provider,names", [("google", "Gmail, Google Calendar, Google Docs"),
                                            ("microsoft", "Outlook, Outlook Calendar, Word")])
def test_one_sign_in_connects_mail_calendar_and_docs(client, pg_conn, test_user, accounts, provider, names):
    done = _sign_in(client, provider)

    assert done.headers["location"].startswith(f"/account/connections/{provider}/mail?message=")
    assert names in client.get(done.headers["location"]).text
    page = client.get("/account/connections").text
    assert names in page and "ana@acme.example" in page
    for table in ("user_email_connections", "user_calendar_connections", "user_docs_connections"):
        row = pg_conn.execute(f"SELECT provider_account_email FROM {table} WHERE user_id = %s AND provider = %s",
                              (test_user["id"], provider)).fetchone()
        assert row["provider_account_email"] == "ana@acme.example", table
    assert accounts.asked[0][1].endswith(f"/oauth/account/{provider}/callback")


def test_a_refused_sign_in_says_so_and_saves_nothing(client, pg_conn, test_user, accounts):
    done = _sign_in(client, "google", code="bad")
    assert "/account/connections?error=" in done.headers["location"]
    assert pg_conn.execute("SELECT count(*) AS n FROM user_email_connections WHERE user_id = %s", (test_user["id"],)).fetchone()["n"] == 0


def test_an_account_not_set_up_on_the_site_says_so(client):
    fake = FakeAccounts(configured=False)
    app.dependency_overrides[get_workspace_accounts] = lambda: fake
    try:
        page = client.get("/account/connections").text
        start = client.get("/account/connect/microsoft", follow_redirects=False)
    finally:
        app.dependency_overrides.pop(get_workspace_accounts, None)
    assert "Not set up on this site yet" in page and "isn%27t%20set%20up" in start.headers["location"]


def test_each_service_uses_the_providers_one_app_unless_it_has_its_own():
    with mock.patch.dict(os.environ, {"GOOGLE_CLIENT_ID": "shared", "GOOGLE_CLIENT_SECRET": "s",
                                      "GOOGLE_DOCS_CLIENT_ID": "own-docs-app"}):
        s = Settings()
    assert (s.google_gmail_client_id, s.google_calendar_client_id, s.google_docs_client_id) == ("shared", "shared", "own-docs-app")


def test_sources_contains_account_sign_in_without_a_separate_accounts_menu(client, org_id, accounts):
    sources = client.get(f"/orgs/{org_id}/sources").text
    assert sources.count('aria-label="Google Workspace source"') == 1
    assert sources.count('aria-label="Microsoft 365 source"') == 1
    assert 'href="/account/connect/google"' in sources and 'href="/account/connect/microsoft"' in sources
    assert "Your accounts" not in sources
    assert "Gmail or Outlook" not in sources and "Google or Microsoft Calendar" not in sources
    for path in ("/email", "/calendar", "/docs"):
        page = client.get(path).text
        assert "Connect only this service" in page and 'href="/account/connections"' in page, path


def test_legacy_accounts_link_redirects_to_sources_and_preserves_feedback(client, org_id):
    response = client.get("/account/connections?message=Connected%20Google&error=Try%20again", follow_redirects=False)
    destination = urlsplit(response.headers["location"])
    assert response.status_code == 303
    assert destination.path == f"/orgs/{org_id}/sources"
    assert parse_qs(destination.query) == {"message": ["Connected Google"], "error": ["Try again"]}


def test_legacy_link_uses_a_membership_checked_remembered_organization(client, pg_conn, test_user):
    second = str(pg_conn.execute("INSERT INTO orgs(name) VALUES ('Second') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs(user_id, org_id) VALUES (%s,%s)", (test_user["id"], second))
    client.cookies.set("ondatrace_last_org", second)
    response = client.get("/account/connections", follow_redirects=False)
    assert response.headers["location"] == f"/orgs/{second}/sources"
    pg_conn.execute("DELETE FROM user_orgs WHERE user_id = %s AND org_id = %s", (test_user["id"], second))
    response = client.get("/account/connections", follow_redirects=False)
    assert second not in response.headers["location"]


def test_person_without_an_organization_can_still_manage_personal_sources(client, pg_conn, test_user, accounts):
    pg_conn.execute("DELETE FROM user_orgs WHERE user_id = %s", (test_user["id"],))
    response = client.get("/account/connections")
    assert response.status_code == 200
    assert "Sources — Ondatrace" in response.text and 'href="/account/connect/google"' in response.text
    assert "Your accounts" not in response.text


def test_sources_only_displays_the_viewing_persons_account(client, pg_conn, test_user, member_user, org_id, accounts):
    workspace_accounts.connect(pg_conn, member_user["id"], "google",
                               {"access_token": "other", "refresh_token": "other"}, "private@other.example")
    page = client.get(f"/orgs/{org_id}/sources").text
    assert "private@other.example" not in page
    assert 'href="/account/connect/google"' in page


def test_sources_groups_connected_mail_and_calendar_with_their_account(client, pg_conn, test_user, org_id, accounts):
    _sign_in(client, "google")
    page = client.get(f"/orgs/{org_id}/sources").text
    card = page.split('aria-label="Google Workspace source"')[1].split("</article>")[0]
    assert "Connected</span>" in card and "ana@acme.example" in card
    assert "Choose what mail to read" in card and "Manage services" in card
    assert "Sync signals" in card and "Sync meetings" in card
    assert "<b>Gmail</b>" not in page and "<b>Google Calendar</b>" not in page


def test_after_connecting_gmail_ondatrace_proposes_what_to_skip_and_the_person_decides(client, pg_conn, test_user, accounts):
    done = _sign_in(client, "google")
    page = client.get(done.headers["location"]).text
    assert 'value="CATEGORY_PROMOTIONS|Promotions" checked' in page
    assert 'value="CATEGORY_UPDATES|Updates">' in page and "Family" in page

    saved = client.post("/account/connections/google/mail",
                        data={"skip": ["Label_1|Family", "CATEGORY_SOCIAL|Social"]}, follow_redirects=False)
    assert saved.headers["location"].startswith("/account/connections?message=")
    row = pg_conn.execute("SELECT skip_labels, read_choices_confirmed_at FROM user_email_connections "
                          "WHERE user_id = %s AND provider = 'google'", (test_user["id"],)).fetchone()
    assert row["skip_labels"] == [{"id": "Label_1", "name": "Family"}, {"id": "CATEGORY_SOCIAL", "name": "Social"}]
    assert row["read_choices_confirmed_at"] is not None
    assert "Mail: skipping Family, Social" in client.get("/account/connections").text


def test_outlook_offers_the_other_tab_without_assuming_it(client, test_user, accounts):
    done = _sign_in(client, "microsoft")
    page = client.get(done.headers["location"]).text
    assert 'value="other|Other">' in page and "Focused" in page
    client.post("/account/connections/microsoft/mail", data={})
    assert "Mail: reading everything" in client.get("/account/connections").text


def test_the_mail_page_without_a_connection_goes_back_to_your_accounts(client, accounts):
    response = client.get("/account/connections/google/mail", follow_redirects=False)
    assert response.headers["location"] == "/account/connections"

