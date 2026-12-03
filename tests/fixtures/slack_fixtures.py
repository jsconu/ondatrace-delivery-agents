"""FakeSlackClient -- mirrors FakeStripeClient's role exactly: lets webapp/connector tests exercise
real OAuth-connect, channel-picking, send, and pull logic without ever calling the real Slack API.
"""

from __future__ import annotations

from datetime import datetime


class FakeSlackClient:
    configured = True

    def __init__(self):
        self.scripted_channels: list[dict] = [
            {"id": "C_GENERAL", "name": "general"}, {"id": "C_RANDOM", "name": "random"},
        ]
        self.scripted_messages: list[dict] = []
        self.scripted_members: dict[str, set[str]] = {}  # channel id -> member emails
        self.member_lookup_error: str | None = None
        self.not_in: list[str] = []  # channels the bot hasn't joined: history says not_in_channel
        self.joined: list[str] = []
        self.join_error: str | None = None
        self.sent_messages: list[dict] = []
        self.built_authorize_urls: list[tuple[str, str]] = []
        self.exchanged_codes: list[tuple[str, str]] = []
        self._next_ts = 1000

    def _new_ts(self) -> str:
        self._next_ts += 1
        return f"{self._next_ts}.000000"

    def build_authorize_url(self, state: str, redirect_uri: str) -> str:
        self.built_authorize_urls.append((state, redirect_uri))
        return f"https://slack.example/oauth/v2/authorize?state={state}&redirect_uri={redirect_uri}"

    def exchange_code_for_token(self, code: str, redirect_uri: str) -> dict:
        self.exchanged_codes.append((code, redirect_uri))
        return {
            "ok": True, "access_token": "xoxb-fake-token", "team": {"id": "T123", "name": "Fake Team"},
            "bot_user_id": "B123",
        }

    def list_channels(self, bot_token: str, include_private: bool = False) -> list[dict]:
        return [c for c in self.scripted_channels if include_private or not c.get("is_private")]

    def join_channel(self, bot_token: str, channel_id: str) -> None:
        if self.join_error:
            from pmo_agents.connectors.errors import SlackApiError
            raise SlackApiError(self.join_error)
        self.joined.append(channel_id)
        self.not_in = [c for c in self.not_in if c != channel_id]

    def channel_member_emails(self, bot_token: str, channel_id: str) -> set[str]:
        if self.member_lookup_error:
            from pmo_agents.connectors.errors import SlackApiError
            raise SlackApiError(self.member_lookup_error)
        return set(self.scripted_members.get(channel_id, set()))

    def post_message(self, bot_token: str, channel_id: str, text: str) -> dict:
        ts = self._new_ts()
        self.sent_messages.append({"channel_id": channel_id, "text": text, "ts": ts})
        return {"ok": True, "ts": ts, "channel": channel_id}

    def fetch_channel_history(self, bot_token: str, channel_id: str, oldest: datetime | None) -> list[dict]:
        if channel_id in self.not_in:
            from pmo_agents.connectors.errors import SlackApiError
            raise SlackApiError("not_in_channel")
        return self.scripted_messages

    def get_permalink(self, bot_token: str, channel_id: str, message_ts: str) -> str:
        return f"https://example.slack.com/archives/{channel_id}/p{message_ts.replace('.', '')}"

