"""Microsoft sign-in for the read-only Teams channel source (native_signals.TeamsSignalConnector).

A member signs in with their work account, picks one channel from the teams they belong to, and
Ondatrace reads that channel's messages and replies. The refresh token is kept in the encrypted
org_connectors.credentials, so reading continues after the hour-long access token expires.

Permissions, all read-only and delegated (Ondatrace sees only what the signed-in member can see):
- User.Read: who signed in.
- Team.ReadBasic.All, Channel.ReadBasic.All: the teams and channels to choose from.
- ChannelMessage.Read.All: the chosen channel's messages. Microsoft requires an administrator of
  the customer's Microsoft 365 to approve this one (docs/microsoft_365_it_approval.md).
- offline_access: a refresh token.
Work and school accounts only: personal Microsoft accounts have no Teams channels.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import httpx

from pmo_agents.config import settings
from pmo_agents.connectors.errors import ConnectorError

_TENANT = "organizations"
_AUTHORIZE_URL = f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/authorize"
_TOKEN_URL = f"https://login.microsoftonline.com/{_TENANT}/oauth2/v2.0/token"
_GRAPH = "https://graph.microsoft.com/v1.0"
SCOPES = " ".join([
    "offline_access",
    "https://graph.microsoft.com/User.Read",
    "https://graph.microsoft.com/Team.ReadBasic.All",
    "https://graph.microsoft.com/Channel.ReadBasic.All",
    "https://graph.microsoft.com/ChannelMessage.Read.All",
])
MAX_TEAMS = 50
# Renew this long before the access token runs out, so a read never starts with a dying token.
REFRESH_MARGIN = timedelta(minutes=5)


def credentials_from_token(token_data: dict, previous_refresh_token: str | None = None) -> dict:
    """The encrypted credentials to keep from a token response."""
    access_token = str(token_data.get("access_token") or "").strip()
    refresh_token = str(token_data.get("refresh_token") or previous_refresh_token or "").strip()
    if not access_token or not refresh_token:
        raise ConnectorError("Microsoft didn't return lasting read access; connect Teams again")
    try:
        lifetime = int(token_data.get("expires_in") or 3600)
    except (TypeError, ValueError):
        lifetime = 3600
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=max(60, min(lifetime, 86400)))
    return {"access_token": access_token, "refresh_token": refresh_token, "expires_at": expires_at.isoformat()}


def needs_refresh(credentials: dict, now: datetime | None = None) -> bool:
    try:
        expires_at = datetime.fromisoformat(str(credentials.get("expires_at")))
    except ValueError:
        return True
    return expires_at - REFRESH_MARGIN <= (now or datetime.now(timezone.utc))


def renew(conn, org_id: str, connector_id: str, client: "TeamsOAuthClient", *, rejected_token: str | None = None) -> dict:
    """The Teams source's credentials, renewed first when they're about to expire, or when Microsoft
    just rejected `rejected_token` and nobody has renewed it since (connectors.org_credentials)."""
    from pmo_agents.connectors import org_credentials

    def needed(creds: dict) -> bool:
        return needs_refresh(creds) or (rejected_token is not None and creds.get("access_token") == rejected_token)

    def refresh(creds: dict) -> dict:
        if not creds.get("refresh_token") or not client.configured:
            raise ConnectorError("Teams authorization expired; reconnect this source")
        return credentials_from_token(client.refresh_access_token(creds["refresh_token"]), creds["refresh_token"])

    return org_credentials.renew(conn, org_id, connector_id, refresh, needed=needed)


class TeamsOAuthClient:
    def __init__(self, *, transport: httpx.BaseTransport | None = None):
        self.transport = transport

    @property
    def configured(self) -> bool:
        """Whether this site has the Microsoft app credentials. Without them, sending someone to sign
        in only shows Microsoft's own error page."""
        return bool(settings.microsoft_teams_client_id and settings.microsoft_teams_client_secret)

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=30.0, transport=self.transport, follow_redirects=False)

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        if not self.configured:
            raise ConnectorError("Teams sign-in isn't set up on this Ondatrace site yet")
        return _AUTHORIZE_URL + "?" + urlencode({
            "client_id": settings.microsoft_teams_client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "response_mode": "query",
            "scope": SCOPES,
            "state": state,
            "prompt": "select_account",
        })

    def _post_token(self, data: dict) -> dict:
        with self._client() as client:
            response = client.post(_TOKEN_URL, data={
                **data,
                "client_id": settings.microsoft_teams_client_id,
                "client_secret": settings.microsoft_teams_client_secret,
                "scope": SCOPES,
            })
        if response.is_error or response.is_redirect:
            raise ConnectorError(f"Microsoft sign-in failed (HTTP {response.status_code})")
        payload = response.json()
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise ConnectorError("Microsoft sign-in returned an invalid token response")
        return payload

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        return self._post_token({"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri})

    def refresh_access_token(self, refresh_token: str) -> dict:
        return self._post_token({"grant_type": "refresh_token", "refresh_token": refresh_token})

    def _graph(self, client: httpx.Client, path: str, access_token: str) -> list[dict]:
        response = client.get(f"{_GRAPH}{path}", headers={"Authorization": f"Bearer {access_token}"})
        if response.status_code in (401, 403):
            raise ConnectorError("Microsoft turned down the request; connect Teams again")
        if response.is_error or response.is_redirect:
            raise ConnectorError(f"Microsoft Teams read failed (HTTP {response.status_code})")
        data = response.json()
        rows = data.get("value") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ConnectorError("Microsoft Teams sent a response Ondatrace didn't expect")
        return [r for r in rows if isinstance(r, dict) and r.get("id")]

    def list_channels(self, access_token: str) -> list[dict]:
        """Every channel in the teams the signed-in member belongs to, as
        {team_id, team_name, channel_id, channel_name}, sorted by team then channel."""
        from urllib.parse import quote
        out = []
        with self._client() as client:
            teams = self._graph(client, "/me/joinedTeams", access_token)[:MAX_TEAMS]
            for team in teams:
                for channel in self._graph(client, f"/teams/{quote(str(team['id']), safe='')}/channels", access_token):
                    out.append({
                        "team_id": str(team["id"]), "team_name": str(team.get("displayName") or "Team"),
                        "channel_id": str(channel["id"]), "channel_name": str(channel.get("displayName") or "Channel"),
                    })
        return sorted(out, key=lambda c: (c["team_name"].casefold(), c["channel_name"].casefold()))
