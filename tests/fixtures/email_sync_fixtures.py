"""FakeEmailClient -- mirrors tests/fixtures/calendar_fixtures.py::FakeCalendarClient's role
exactly: lets webapp/email_sync tests exercise real OAuth-connect, send, and pull logic without
ever calling the real Gmail/Graph API. Distinct from the EXISTING
tests/fixtures/email_fixtures.py::FakeEmailSender, which fakes the unrelated org-broadcast
notifications.email.EmailSender Protocol -- this fakes the per-user email_sync.base.EmailClient
Protocol instead. One fake class serves BOTH providers (identical Protocol)."""

from __future__ import annotations

from datetime import datetime

from pmo_agents.email_sync.errors import EmailAuthError


class FakeEmailClient:
    configured = True

    def __init__(self, should_fail_refresh: bool = False, should_fail_send: bool = False):
        self.should_fail_refresh = should_fail_refresh
        self.should_fail_send = should_fail_send
        self.scripted_messages: list = []  # list[EmailMessage]
        self.sent_messages: list[dict] = []
        self.built_authorize_urls: list[tuple[str, str]] = []
        self.exchanged_codes: list[tuple[str, str]] = []
        self.refresh_calls: list[str] = []

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        self.built_authorize_urls.append((state, redirect_uri))
        return f"https://email.example/oauth/authorize?state={state}&redirect_uri={redirect_uri}"

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        self.exchanged_codes.append((code, redirect_uri))
        return {"access_token": "fake-access-token", "refresh_token": "fake-refresh-token", "expires_in": 3600}

    def refresh_access_token(self, refresh_token: str) -> dict:
        self.refresh_calls.append(refresh_token)
        if self.should_fail_refresh:
            raise EmailAuthError("simulated refresh failure -- reconnect required")
        return {"access_token": "fake-refreshed-token", "expires_in": 3600}

    def fetch_account_email(self, access_token: str) -> str | None:
        return "fake-user@example.com"

    def list_recent_messages(self, access_token: str, since: datetime | None) -> list:
        return self.scripted_messages

    def send_message(self, access_token: str, to_address: str, subject: str, body: str) -> str | None:
        if self.should_fail_send:
            raise RuntimeError("simulated send failure")
        self.sent_messages.append({"to": to_address, "subject": subject, "body": body})
        return f"fake-msg-{len(self.sent_messages)}"
