"""Atlassian sign-in (OAuth 2.0 three-legged) for connecting Jira in one click.

Ondatrace is registered once with Atlassian (developer.atlassian.com, docs/connections_setup.md);
every customer then clicks Connect, accepts on Atlassian's own screen, and comes back connected to
each Jira site they chose -- no token to make or paste. Connecting a site for the organization only
reads (read:jira-work, plus offline_access for a refresh token). A person who approves changes signs in
once more for themselves with WRITE_SCOPES, so changes go to Jira as them (connectors/jira_write.py).

Atlassian rotates refresh tokens: each refresh returns a new one and the old one stops working, so
pmo_agents.jira_import saves a refreshed pair the moment it arrives.

Contract checked 2026-10-06: https://developer.atlassian.com/cloud/jira/platform/oauth-2-3lo-apps/
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

from pmo_agents.config import settings
from pmo_agents.connectors.errors import ConnectorError

AUTHORIZE_URL = "https://auth.atlassian.com/authorize"
TOKEN_URL = "https://auth.atlassian.com/oauth/token"
RESOURCES_URL = "https://api.atlassian.com/oauth/token/accessible-resources"
JIRA_SCOPE = "read:jira-work"
SCOPES = f"{JIRA_SCOPE} offline_access"
# A person's own sign-in for approving changes: also write issues and find people to assign.
WRITE_SCOPES = f"{JIRA_SCOPE} write:jira-work read:jira-user offline_access"


class AtlassianOAuthClient:
    def __init__(self, *, transport: httpx.BaseTransport | None = None):
        self.transport = transport

    @property
    def configured(self) -> bool:
        return bool(settings.atlassian_client_id and settings.atlassian_client_secret)

    def build_authorize_url(self, state: str, redirect_uri: str, scopes: str = SCOPES) -> str:
        if not self.configured:
            raise ConnectorError("Atlassian sign-in isn't set up on this Ondatrace site yet.")
        return AUTHORIZE_URL + "?" + urlencode({
            "audience": "api.atlassian.com", "client_id": settings.atlassian_client_id, "scope": scopes,
            "redirect_uri": redirect_uri, "state": state, "response_type": "code", "prompt": "consent",
        })

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=20.0, follow_redirects=False, transport=self.transport)

    def _tokens(self, body: dict) -> dict:
        """{access_token, refresh_token, expires_at (ISO)} from a token request."""
        with self._client() as client:
            response = client.post(TOKEN_URL, json={
                **body, "client_id": settings.atlassian_client_id, "client_secret": settings.atlassian_client_secret,
            })
        if response.status_code in (400, 401, 403):
            raise ConnectorError("Atlassian turned down the sign-in. Connect Jira again.")
        if response.is_error:
            raise ConnectorError("Couldn't reach Atlassian right now. Try again in a moment.")
        payload = response.json()
        if not isinstance(payload, dict) or not payload.get("access_token") or not payload.get("refresh_token"):
            raise ConnectorError("Atlassian sent a sign-in Ondatrace didn't expect. Connect Jira again.")
        expires_in = int(payload.get("expires_in") or 3600)
        return {
            "access_token": payload["access_token"], "refresh_token": payload["refresh_token"],
            "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat(),
        }

    def exchange_code(self, code: str, redirect_uri: str) -> dict:
        return self._tokens({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})

    def refresh(self, refresh_token: str) -> dict:
        return self._tokens({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def jira_sites(self, access_token: str) -> list[dict]:
        """The Jira sites the person allowed, as {cloud_id, url, name}: only ones granted read:jira-work."""
        with self._client() as client:
            response = client.get(RESOURCES_URL, headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"})
        if response.is_error:
            raise ConnectorError("Couldn't list your Jira sites. Connect Jira again.")
        payload = response.json()
        if not isinstance(payload, list):
            raise ConnectorError("Atlassian sent a site list Ondatrace didn't expect.")
        return [
            {"cloud_id": r["id"], "url": r["url"], "name": r.get("name") or r["url"]}
            for r in payload
            if isinstance(r, dict) and isinstance(r.get("id"), str) and isinstance(r.get("url"), str)
            and JIRA_SCOPE in (r.get("scopes") or [])
        ]
