"""CommsConnector implementation backed by real Slack (Phase 50). Slack has no "tasks" concept, so
only the comms side exists here -- unlike mcp_adapter.py, which implements both PPMConnector and
CommsConnector.
"""

from __future__ import annotations

from datetime import datetime, timezone
import httpx

from pmo_agents.connectors.base import ExternalComm, SendResult
from pmo_agents.connectors.slack_client import RealSlackClient, SlackClient
from pmo_agents.connectors.errors import SlackApiError


class SlackCommsConnector:
    """config: {"channel_id", "channel_name"?}. credentials: {"bot_token", "team_id"?, "team_name"?,
    "bot_user_id"?}.

    Takes an OPTIONAL slack_client seam (defaulting to a real RealSlackClient()) -- a deliberate
    deviation from mcp_adapter.py's precedent, which needs no such seam because ITS tests round-trip
    against a real bundled local subprocess (demo_mcp_server.py). There's no equivalent "real Slack
    server" to test against, so this instead mirrors billing/stripe_client.py's Protocol-swap
    pattern: tests construct this directly with slack_client=FakeSlackClient(), bypassing the
    registry (which only ever calls factory(config, credentials) with 2 positional args -- this
    third kwarg simply takes its default there, no signature conflict).
    """

    def __init__(self, config: dict, credentials: dict, slack_client: SlackClient | None = None):
        self.config = config
        self.credentials = credentials
        self.slack_client = slack_client or RealSlackClient()

    def pull_comms(self, since: datetime | None = None) -> list[ExternalComm]:
        token, channel = self.credentials["bot_token"], self.config["channel_id"]
        try:
            raw_messages = self.slack_client.fetch_channel_history(token, channel, since)
        except SlackApiError as exc:
            # A chosen public channel the bot isn't in yet: join it and read again, so nobody has to
            # /invite it. A private channel, or a workspace that hasn't granted channels:join, still
            # needs the invite, and the original not_in_channel is what the person sees.
            if exc.slack_error_code != "not_in_channel" or self.config.get("is_private"):
                raise
            try:
                self.slack_client.join_channel(token, channel)
            except SlackApiError:
                raise exc from None
            raw_messages = self.slack_client.fetch_channel_history(token, channel, since)
        comms = []
        for raw in raw_messages:
            # Drop joins/leaves/bot-edit notices etc. -- only real, plain messages carry a "text"
            # a human actually typed. Edits/deletes are reconciled by the signed event handler;
            # history carries edited.ts so an in-flight old pull cannot restore retired text.
            if raw.get("subtype"):
                continue
            permalink = raw.get('permalink')
            if not permalink:
                try:
                    permalink = self.slack_client.get_permalink(self.credentials['bot_token'], self.config['channel_id'], raw['ts'])
                except (httpx.HTTPError, SlackApiError):
                    permalink = None  # a failed link lookup must not discard valid evidence
            comms.append(
                ExternalComm(
                    external_id=raw["ts"],
                    author=raw.get("user"),  # Slack's raw user id, NOT a resolved display name --
                                              # that needs a separate users.info call per distinct
                                              # author, explicitly out of scope for v1.
                    body=raw.get("text", ""),
                    occurred_at=datetime.fromtimestamp(float(raw["ts"]), tz=timezone.utc),
                    source_url=permalink,
                    source_revision=(raw.get('edited') or {}).get('ts') or raw['ts'],
                )
            )
        return comms

    def send_message(self, channel: str, text: str) -> SendResult:
        channel_id = channel or self.config["channel_id"]
        result = self.slack_client.post_message(self.credentials["bot_token"], channel_id, text)
        return SendResult(
            external_message_id=result.get("ts"), delivered_at=datetime.now(timezone.utc), raw=result,
        )
