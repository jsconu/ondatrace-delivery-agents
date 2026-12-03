"""The only module that talks to Slack's own API (Phase 50) -- mirrors voice/stt_client.py's and
billing/stripe_client.py's exact Protocol-based seam: everything downstream (the OAuth routes,
SlackCommsConnector) depends only on the SlackClient protocol, so tests substitute a fake without
ever making a real HTTP call.

Confirmed against Slack's own OAuth v2 / Web API docs directly (2026-09-06), not from memory --
re-verify if this stops working, since vendor APIs can drift. Every Slack Web API endpoint wraps
its result in its own {"ok": bool, ...} envelope ON TOP OF a plain HTTP 200 -- httpx's
raise_for_status() alone never catches an in-band Slack failure (e.g. "channel_not_found",
"not_in_channel", "invalid_auth"), so every call here also checks data["ok"] explicitly and raises
SlackApiError on failure.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

import httpx

from pmo_agents.config import settings
from pmo_agents.connectors.errors import SlackApiError

_AUTHORIZE_URL = "https://slack.com/oauth/v2/authorize"
_OAUTH_ACCESS_URL = "https://slack.com/api/oauth.v2.access"
_CONVERSATIONS_LIST_URL = "https://slack.com/api/conversations.list"
_CHAT_POST_MESSAGE_URL = "https://slack.com/api/chat.postMessage"
_CONVERSATIONS_HISTORY_URL = "https://slack.com/api/conversations.history"
_CONVERSATIONS_MEMBERS_URL = "https://slack.com/api/conversations.members"
_CONVERSATIONS_JOIN_URL = "https://slack.com/api/conversations.join"
_USERS_INFO_URL = "https://slack.com/api/users.info"

# chat:write to send; channels:read/channels:history for public channels; groups:read/groups:history
# for private ones; users:read/users:read.email to match a private channel's members to Ondatrace
# accounts, so only they can read what came from it (source_access.py).
# channels:join lets the bot join a chosen public channel itself, so nobody has to /invite it there.
_BOT_SCOPES = ("chat:write,channels:read,channels:history,channels:join,groups:read,groups:history,"
               "users:read,users:read.email")


def _check_ok(data: dict) -> dict:
    if not data.get("ok"):
        raise SlackApiError(data.get("error", "unknown_error"))
    return data


class SlackClient(Protocol):
    @property
    def configured(self) -> bool:
        """Whether this deployment has the provider's app credentials. Required: connect routes read it before sending
        anyone to Slack, and a client without it would send them to Slack's "missing client_id" page."""
        ...

    def build_authorize_url(self, state: str, redirect_uri: str) -> str: ...
    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict: ...
    def list_channels(self, bot_token: str, include_private: bool = False) -> list[dict]: ...
    def channel_member_emails(self, bot_token: str, channel_id: str) -> set[str]: ...
    def join_channel(self, bot_token: str, channel_id: str) -> None: ...
    def post_message(self, bot_token: str, channel_id: str, text: str) -> dict: ...
    def fetch_channel_history(self, bot_token: str, channel_id: str, oldest: datetime | None) -> list[dict]: ...
    def get_permalink(self, bot_token: str, channel_id: str, message_ts: str) -> str | None: ...


class RealSlackClient:
    @property
    def configured(self) -> bool:
        return bool(settings.slack_client_id and settings.slack_client_secret)

    def get_permalink(self, bot_token: str, channel_id: str, message_ts: str) -> str | None:
        with httpx.Client(timeout=15.0) as client:
            response = client.get('https://slack.com/api/chat.getPermalink',
                                  headers={'Authorization': f'Bearer {bot_token}'},
                                  params={'channel': channel_id, 'message_ts': message_ts})
        response.raise_for_status()
        return _check_ok(response.json()).get('permalink')

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        params = httpx.QueryParams(
            {
                "client_id": settings.slack_client_id,
                "scope": _BOT_SCOPES,
                "redirect_uri": redirect_uri,
                "state": state,
            }
        )
        return f"{_AUTHORIZE_URL}?{params}"

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _OAUTH_ACCESS_URL,
                data={
                    "client_id": settings.slack_client_id,
                    "client_secret": settings.slack_client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                },
            )
        response.raise_for_status()
        return _check_ok(response.json())

    def list_channels(self, bot_token: str, include_private: bool = False) -> list[dict]:
        """Public channels, plus the private ones the bot has been invited to when include_private.
        A workspace that installed the app before it asked for groups:read just gets public ones."""
        headers = {"Authorization": f"Bearer {bot_token}"}
        types = "public_channel,private_channel" if include_private else "public_channel"
        channels, cursor = [], None
        with httpx.Client(timeout=30.0) as client:
            for _ in range(100):
                response = client.get(
                    _CONVERSATIONS_LIST_URL, headers=headers,
                    params={"types": types, "exclude_archived": "true", "limit": 1000,
                            **({"cursor": cursor} if cursor else {})},
                )
                response.raise_for_status()
                try:
                    data = _check_ok(response.json())
                except SlackApiError as exc:
                    if include_private and "missing_scope" in str(exc):
                        return self.list_channels(bot_token)
                    raise
                channels.extend({"id": c["id"], "name": c["name"], "is_private": bool(c.get("is_private")),
                                 "is_member": bool(c.get("is_member"))} for c in data.get("channels", [])
                                if not c.get("is_archived"))
                cursor = (data.get("response_metadata") or {}).get("next_cursor", "").strip()
                if not cursor:
                    return channels
        raise SlackApiError("channel_list_incomplete")

    def join_channel(self, bot_token: str, channel_id: str) -> None:
        """Join a public channel (channels:join). Private channels can't be joined, only invited to."""
        with httpx.Client(timeout=30.0) as client:
            response = client.post(_CONVERSATIONS_JOIN_URL, headers={"Authorization": f"Bearer {bot_token}"},
                                   json={"channel": channel_id})
        response.raise_for_status()
        _check_ok(response.json())

    def channel_member_emails(self, bot_token: str, channel_id: str) -> set[str]:
        """The email addresses of a channel's human members (lowercased), to match Ondatrace accounts.
        Raises SlackApiError if Slack refuses (e.g. users:read.email not granted), so callers fail closed."""
        headers = {"Authorization": f"Bearer {bot_token}"}
        members: list[str] = []
        cursor = None
        with httpx.Client(timeout=30.0) as client:
            for _ in range(20):  # 20 pages of 1,000 members is far beyond any project channel
                params = {"channel": channel_id, "limit": 1000, **({"cursor": cursor} if cursor else {})}
                response = client.get(_CONVERSATIONS_MEMBERS_URL, headers=headers, params=params)
                response.raise_for_status()
                data = _check_ok(response.json())
                members += data.get("members", [])
                cursor = (data.get("response_metadata") or {}).get("next_cursor")
                if not cursor:
                    break
            emails = set()
            for member in members:
                response = client.get(_USERS_INFO_URL, headers=headers, params={"user": member})
                response.raise_for_status()
                user = _check_ok(response.json()).get("user") or {}
                email = (user.get("profile") or {}).get("email")
                if email and not user.get("is_bot") and not user.get("deleted"):
                    emails.add(email.strip().lower())
        return emails

    def post_message(self, bot_token: str, channel_id: str, text: str) -> dict:
        headers = {"Authorization": f"Bearer {bot_token}"}
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                _CHAT_POST_MESSAGE_URL, headers=headers,
                json={"channel": channel_id, "text": text},
            )
        response.raise_for_status()
        return _check_ok(response.json())

    def fetch_channel_history(self, bot_token: str, channel_id: str, oldest: datetime | None) -> list[dict]:
        headers = {"Authorization": f"Bearer {bot_token}"}
        params = {"channel": channel_id}
        if oldest is not None:
            # Slack's `oldest` param is seconds.microseconds since the epoch, NOT ISO format --
            # deliberately different from mcp_adapter.py's own since.isoformat() convention; don't
            # "fix" this to match that precedent, they're genuinely different vendor requirements.
            params["oldest"] = f"{oldest.timestamp():.6f}"
        with httpx.Client(timeout=30.0) as client:
            response = client.get(_CONVERSATIONS_HISTORY_URL, headers=headers, params=params)
        response.raise_for_status()
        data = _check_ok(response.json())
        return data.get("messages", [])

