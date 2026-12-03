"""A chosen public Slack channel the bot isn't in yet gets joined automatically (channels:join);
private channels, and workspaces that haven't granted the permission, still need /invite."""

import pytest

from pmo_agents.connectors.errors import SlackApiError
from pmo_agents.connectors.slack_adapter import SlackCommsConnector
from tests.fixtures.slack_fixtures import FakeSlackClient

CREDS = {"bot_token": "xoxb-fake"}


def _fake(channel):
    fake = FakeSlackClient()
    fake.not_in = [channel]
    fake.scripted_messages = [{"type": "message", "ts": "1700000000.000100", "user": "U1", "text": "hi"}]
    return fake


def test_public_channel_is_joined_and_read():
    fake = _fake("C1")
    comms = SlackCommsConnector({"channel_id": "C1", "is_private": False}, CREDS, slack_client=fake).pull_comms()
    assert fake.joined == ["C1"] and [c.body for c in comms] == ["hi"]


def test_private_channel_is_never_joined():
    fake = _fake("G1")
    with pytest.raises(SlackApiError) as exc:
        SlackCommsConnector({"channel_id": "G1", "is_private": True}, CREDS, slack_client=fake).pull_comms()
    assert exc.value.slack_error_code == "not_in_channel" and exc.value.needs_person and fake.joined == []


def test_without_the_join_permission_the_invite_is_still_asked_for():
    fake = _fake("C1")
    fake.join_error = "missing_scope"
    with pytest.raises(SlackApiError) as exc:
        SlackCommsConnector({"channel_id": "C1"}, CREDS, slack_client=fake).pull_comms()
    assert exc.value.slack_error_code == "not_in_channel"  # what the person can act on: invite the bot
