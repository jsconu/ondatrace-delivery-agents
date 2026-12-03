"""A provider whose app credentials aren't set on this deployment must never send anyone to its sign-in
page: Google and Microsoft only show a bare "missing client_id" error there."""

import pytest

from pmo_agents.email_sync.gmail_client import GmailClient
from webapp.deps import get_gmail_client
from webapp.main import app


@pytest.fixture
def unconfigured_gmail(monkeypatch):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "google_gmail_client_id", None)
    monkeypatch.setattr(settings, "google_gmail_client_secret", None)
    app.dependency_overrides[get_gmail_client] = lambda: GmailClient()
    yield
    app.dependency_overrides.pop(get_gmail_client, None)


def test_connecting_gmail_before_it_is_set_up_explains_instead_of_redirecting_to_google(client, unconfigured_gmail):
    resp = client.get("/email/connect/google", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/email?error=")
    assert "accounts.google.com" not in resp.headers["location"]
    assert "set up on this Ondatrace site yet" in client.get(resp.headers["location"]).text


def test_the_real_clients_report_whether_they_are_set_up(monkeypatch):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "google_gmail_client_id", "id")
    monkeypatch.setattr(settings, "google_gmail_client_secret", None)
    assert GmailClient().configured is False
    monkeypatch.setattr(settings, "google_gmail_client_secret", "secret")
    assert GmailClient().configured is True
