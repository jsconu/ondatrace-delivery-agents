"""Private Slack channels: only the channel's members can read what came from it
(connectors/slack_private.py)."""

import pytest

from pmo_agents.connectors.sync import sync_signal_messages
from pmo_agents.source_access import can_read_messages
from tests.fixtures.connector_fixtures import seed_org_connector
from tests.fixtures.slack_fixtures import FakeSlackClient


@pytest.fixture()
def fake_slack(monkeypatch):
    from pmo_agents.connectors import slack_adapter
    fake = FakeSlackClient()
    fake.scripted_messages = [{"type": "message", "ts": "1700000000.000100", "user": "U1",
                               "text": "Go-live moves to March"}]
    monkeypatch.setattr(slack_adapter, "RealSlackClient", lambda: fake)
    return fake


@pytest.fixture()
def outsider_id(pg_conn, org_id) -> str:
    user_id = str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('outsider@example.com', 'x') RETURNING id"
    ).fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (user_id, org_id))
    return user_id


def _channel(pg_conn, org_id, *, private: bool):
    return seed_org_connector(
        pg_conn, org_id, None, "slack_signal", "signal",
        config={"channel_id": "G1", "channel_name": "launch-team", "is_private": private},
        credentials={"bot_token": "xoxb-fake", "team_id": "T1"},
    )


def _messages(pg_conn, org_id):
    return [str(r["id"]) for r in pg_conn.execute(
        "SELECT id FROM inbox_messages WHERE org_id = %s", (org_id,)).fetchall()]


def test_private_channel_messages_are_readable_only_by_its_members(pg_conn, org_id, member_id, outsider_id, fake_slack):
    fake_slack.scripted_members = {"G1": {"member@example.com", "someone-without-an-account@example.com"}}
    connector_id = _channel(pg_conn, org_id, private=True)

    assert sync_signal_messages(pg_conn, org_id, connector_id)["messages_created"] == 1
    [mid] = _messages(pg_conn, org_id)
    assert pg_conn.execute("SELECT access_mode FROM inbox_messages WHERE id = %s", (mid,)).fetchone()["access_mode"] == "restricted"
    assert can_read_messages(pg_conn, org_id, member_id, [mid])
    assert not can_read_messages(pg_conn, org_id, outsider_id, [mid])


def test_leaving_the_channel_removes_access_at_the_next_sync(pg_conn, org_id, member_id, fake_slack):
    fake_slack.scripted_members = {"G1": {"member@example.com"}}
    connector_id = _channel(pg_conn, org_id, private=True)
    sync_signal_messages(pg_conn, org_id, connector_id)
    [mid] = _messages(pg_conn, org_id)
    assert can_read_messages(pg_conn, org_id, member_id, [mid])

    fake_slack.scripted_members = {"G1": set()}
    sync_signal_messages(pg_conn, org_id, connector_id)
    assert not can_read_messages(pg_conn, org_id, member_id, [mid])


def test_unknown_membership_fails_closed(pg_conn, org_id, member_id, fake_slack):
    fake_slack.scripted_members = {"G1": {"member@example.com"}}
    connector_id = _channel(pg_conn, org_id, private=True)
    sync_signal_messages(pg_conn, org_id, connector_id)
    [mid] = _messages(pg_conn, org_id)

    fake_slack.member_lookup_error = "missing_scope"
    fake_slack.scripted_messages.append({"type": "message", "ts": "1700000100.000100", "user": "U1", "text": "Second"})
    sync_signal_messages(pg_conn, org_id, connector_id)
    assert not any(can_read_messages(pg_conn, org_id, member_id, [m]) for m in _messages(pg_conn, org_id))
    assert mid in _messages(pg_conn, org_id)  # kept, just hidden until membership can be read again


def test_public_channel_stays_open_to_the_organization(pg_conn, org_id, outsider_id, fake_slack):
    connector_id = _channel(pg_conn, org_id, private=False)
    sync_signal_messages(pg_conn, org_id, connector_id)
    [mid] = _messages(pg_conn, org_id)
    assert pg_conn.execute("SELECT access_mode FROM inbox_messages WHERE id = %s", (mid,)).fetchone()["access_mode"] == "org"
    assert can_read_messages(pg_conn, org_id, outsider_id, [mid])
