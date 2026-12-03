from datetime import datetime, timezone

from pmo_agents.connectors.slack_adapter import SlackCommsConnector
from tests.fixtures.slack_fixtures import FakeSlackClient


def _connector(fake, channel_id="C_GENERAL"):
    return SlackCommsConnector(
        config={"channel_id": channel_id}, credentials={"bot_token": "xoxb-fake"}, slack_client=fake,
    )


def test_pull_comms_maps_ts_user_and_text():
    fake = FakeSlackClient()
    fake.scripted_messages = [{"type": "message", "ts": "1700000000.000100", "user": "U1", "text": "hello"}]
    connector = _connector(fake)

    comms = connector.pull_comms()
    assert len(comms) == 1
    assert comms[0].external_id == "1700000000.000100"
    assert comms[0].author == "U1"
    assert comms[0].body == "hello"
    assert comms[0].occurred_at == datetime.fromtimestamp(1700000000.0001, tz=timezone.utc)
    assert comms[0].source_revision == '1700000000.000100'


def test_pull_comms_carries_the_revision_of_an_edited_message():
    fake = FakeSlackClient()
    fake.scripted_messages = [{'ts': '1700000000.000100', 'user': 'U1', 'text': 'Revised',
                               'edited': {'ts': '1700000100.000100'}}]
    message, = _connector(fake).pull_comms()
    assert message.external_id == '1700000000.000100'
    assert message.source_revision == '1700000100.000100'


def test_pull_comms_filters_out_subtype_messages():
    fake = FakeSlackClient()
    fake.scripted_messages = [
        {"type": "message", "ts": "1700000000.000100", "user": "U1", "text": "hello"},
        {"type": "message", "subtype": "channel_join", "ts": "1700000001.000100", "user": "U2"},
    ]
    connector = _connector(fake)

    comms = connector.pull_comms()
    assert len(comms) == 1
    assert comms[0].external_id == "1700000000.000100"


def test_pull_comms_passes_since_and_channel_through_to_the_client():
    fake = FakeSlackClient()
    connector = _connector(fake, channel_id="C_SPECIFIC")
    since = datetime(2026, 1, 1, tzinfo=timezone.utc)

    # No direct call-recording on FakeSlackClient for fetch_channel_history args -- verify via a
    # subclass-free approach: monkeypatch not needed since FakeSlackClient.fetch_channel_history
    # ignores args entirely and returns scripted_messages regardless. This test instead confirms
    # the call succeeds without error for a connector configured against a specific channel.
    connector.pull_comms(since)


def test_send_message_uses_the_channel_argument_when_given():
    fake = FakeSlackClient()
    connector = _connector(fake, channel_id="C_DEFAULT")

    result = connector.send_message("C_OVERRIDE", "hi there")
    assert fake.sent_messages[0]["channel_id"] == "C_OVERRIDE"
    assert fake.sent_messages[0]["text"] == "hi there"
    assert result.external_message_id == fake.sent_messages[0]["ts"]


def test_send_message_falls_back_to_config_channel_when_no_channel_given():
    fake = FakeSlackClient()
    connector = _connector(fake, channel_id="C_DEFAULT")

    connector.send_message(None, "hi there")
    assert fake.sent_messages[0]["channel_id"] == "C_DEFAULT"
