"""Phase D: the inbound Slack Events API webhook. Uses the real signature scheme end to end (no
fake -- signature verification is pure local HMAC, same reasoning slack_events.py's own module
docstring gives for not needing a Protocol/fake here) against a real slack_signing_secret set via
monkeypatch, mirroring how test_csrf.py/test_rate_limiting.py enable their own settings flags.
"""

import hashlib
import hmac
import json
import time

import pytest

from pmo_agents.config import settings
from tests.fixtures.connector_fixtures import seed_org_connector
from tests.fixtures.portfolio_fixtures import seed_project

SECRET = "test-signing-secret"


def _sign(body: bytes, timestamp: str) -> str:
    basestring = f"v0:{timestamp}:".encode("ascii") + body
    return "v0=" + hmac.new(SECRET.encode("utf-8"), basestring, hashlib.sha256).hexdigest()


def _now() -> str:
    """The route verifies against the real wall clock (no now= override reaches it, unlike the
    pure verify_slack_signature unit tests) -- a fixed historical literal here would fail the
    freshness check for the same reason a real, years-old captured request would."""
    return str(int(time.time()))


def _post(client, payload: dict, timestamp: str | None = None, secret: str | None = SECRET):
    timestamp = timestamp or _now()
    body = json.dumps(payload).encode("utf-8")
    headers = {"content-type": "application/json"}
    if secret is not None:
        headers["x-slack-request-timestamp"] = timestamp
        headers["x-slack-signature"] = _sign(body, timestamp)
    return client.post("/webhooks/slack/events", content=body, headers=headers)


def _pending(conn):
    return {str(r["org_connector_id"]) for r in conn.execute("SELECT org_connector_id FROM pending_connector_syncs").fetchall()}


def test_url_verification_handshake_echoes_the_challenge(client, monkeypatch):
    monkeypatch.setattr(settings, "slack_signing_secret", SECRET)

    resp = _post(client, {"type": "url_verification", "challenge": "abc123"})

    assert resp.status_code == 200
    assert resp.json() == {"challenge": "abc123"}


def test_an_invalid_signature_is_rejected(client, monkeypatch):
    monkeypatch.setattr(settings, "slack_signing_secret", SECRET)
    body = json.dumps({"type": "url_verification", "challenge": "abc123"}).encode("utf-8")

    resp = client.post(
        "/webhooks/slack/events", content=body,
        headers={"x-slack-request-timestamp": "1700000000", "x-slack-signature": "v0=wrong"},
    )

    assert resp.status_code == 400


def test_no_signing_secret_configured_rejects_everything(client, monkeypatch):
    monkeypatch.setattr(settings, "slack_signing_secret", None)

    resp = _post(client, {"type": "url_verification", "challenge": "abc123"}, secret=None)

    assert resp.status_code == 400


def test_a_new_message_marks_the_matching_connector_pending(client, pg_conn, org_id, monkeypatch):
    monkeypatch.setattr(settings, "slack_signing_secret", SECRET)
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        config={"channel_id": "C123"}, credentials={"bot_token": "xoxb-1", "team_id": "T999"},
    )

    resp = _post(client, {
        "type": "event_callback", "team_id": "T999",
        "event": {"type": "message", "channel": "C123", "text": "hello", "user": "U1"},
    })

    assert resp.status_code == 200
    assert _pending(pg_conn) == {connector_id}


def test_a_message_from_this_apps_own_bot_never_marks_anything_pending(client, pg_conn, org_id, monkeypatch):
    """Otherwise every send would re-trigger a sync of itself -- a feedback loop."""
    monkeypatch.setattr(settings, "slack_signing_secret", SECRET)
    project_id = seed_project(pg_conn, org_id, "P1")
    seed_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        config={"channel_id": "C123"}, credentials={"bot_token": "xoxb-1", "team_id": "T999"},
    )

    resp = _post(client, {
        "type": "event_callback", "team_id": "T999",
        "event": {"type": "message", "channel": "C123", "text": "posted by the bot", "bot_id": "B1"},
    })

    assert resp.status_code == 200
    assert _pending(pg_conn) == set()


def test_an_event_with_no_matching_connector_is_a_harmless_no_op(client, pg_conn, monkeypatch):
    monkeypatch.setattr(settings, "slack_signing_secret", SECRET)

    resp = _post(client, {
        "type": "event_callback", "team_id": "T_UNKNOWN",
        "event": {"type": "message", "channel": "C_UNKNOWN", "text": "hi"},
    })

    assert resp.status_code == 200
    assert _pending(pg_conn) == set()


def test_a_non_message_event_type_is_ignored(client, pg_conn, org_id, monkeypatch):
    monkeypatch.setattr(settings, "slack_signing_secret", SECRET)
    project_id = seed_project(pg_conn, org_id, "P1")
    seed_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        config={"channel_id": "C123"}, credentials={"bot_token": "xoxb-1", "team_id": "T999"},
    )

    resp = _post(client, {
        "type": "event_callback", "team_id": "T999",
        "event": {"type": "channel_rename", "channel": "C123"},
    })

    assert resp.status_code == 200
    assert _pending(pg_conn) == set()


def test_repeated_events_for_the_same_connector_collapse_into_one_pending_row(client, pg_conn, org_id, monkeypatch):
    monkeypatch.setattr(settings, "slack_signing_secret", SECRET)
    project_id = seed_project(pg_conn, org_id, "P1")
    connector_id = seed_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        config={"channel_id": "C123"}, credentials={"bot_token": "xoxb-1", "team_id": "T999"},
    )
    event = {
        "type": "event_callback", "team_id": "T999",
        "event": {"type": "message", "channel": "C123", "text": "one"},
    }

    _post(client, event)
    _post(client, {**event, "event": {**event["event"], "text": "two"}})

    rows = pg_conn.execute("SELECT count(*) AS n FROM pending_connector_syncs WHERE org_connector_id = %s", (connector_id,)).fetchone()
    assert rows["n"] == 1


def test_signed_edit_reconciles_the_original_message_before_the_watermark(client, pg_conn, org_id, monkeypatch):
    from datetime import datetime, timezone
    from pmo_agents.connectors.base import ExternalComm
    from pmo_agents.connectors.tools import insert_inbox_message_from_external
    monkeypatch.setattr(settings, 'slack_signing_secret', SECRET)
    cid = seed_org_connector(pg_conn, org_id, None, 'slack_signal', 'signal',
        config={'channel_id': 'C123'}, credentials={'team_id': 'T999', 'bot_token': 'fake'})
    ts = '1700000000.000100'
    old = insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal',
        ExternalComm(ts, 'U1', 'Old commitment', datetime(2023, 11, 14, tzinfo=timezone.utc)))
    pg_conn.execute('UPDATE org_connectors SET last_synced_at = now() WHERE id = %s', (cid,))
    resp = _post(client, {'type': 'event_callback', 'team_id': 'T999', 'event': {
        'type': 'message', 'subtype': 'message_changed', 'channel': 'C123',
        'event_ts': '1700000100.000100', 'message': {'ts': ts, 'user': 'U1', 'text': 'New commitment',
            'edited': {'ts': '1700000100.000100'}},
    }})
    assert resp.status_code == 200
    assert pg_conn.execute('SELECT source_state FROM inbox_messages WHERE id = %s', (old,)).fetchone()['source_state'] == 'superseded'
    fresh = pg_conn.execute('SELECT id, body FROM inbox_messages WHERE external_source = %s AND external_id = %s', (cid, ts)).fetchone()
    assert str(fresh['id']) != old and fresh['body'] == 'New commitment'
    assert _pending(pg_conn) == set()  # no futile forward-only resync is needed for a known edit


def test_signed_delete_is_scoped_to_the_workspace_and_channel(client, pg_conn, org_id, monkeypatch):
    from datetime import datetime, timezone
    from pmo_agents.connectors.base import ExternalComm
    from pmo_agents.connectors.tools import insert_inbox_message_from_external
    monkeypatch.setattr(settings, 'slack_signing_secret', SECRET)
    ids = []
    for team, channel in [('T999', 'C123'), ('OTHER', 'C123'), ('T999', 'OTHER')]:
        cid = seed_org_connector(pg_conn, org_id, None, 'slack_signal', 'signal',
            config={'channel_id': channel}, credentials={'team_id': team, 'bot_token': 'fake'})
        ids.append(insert_inbox_message_from_external(pg_conn, org_id, cid, 'slack_signal',
            ExternalComm('1700000000.000100', 'U1', 'Evidence', datetime(2023, 11, 14, tzinfo=timezone.utc))))
    resp = _post(client, {'type': 'event_callback', 'team_id': 'T999', 'event': {
        'type': 'message', 'subtype': 'message_deleted', 'channel': 'C123',
        'deleted_ts': '1700000000.000100', 'event_ts': '1700000100.000100',
    }})
    assert resp.status_code == 200
    assert [pg_conn.execute('SELECT source_state FROM inbox_messages WHERE id = %s', (mid,)).fetchone()['source_state'] for mid in ids] == ['deleted', 'current', 'current']


@pytest.mark.parametrize('payload', [[], None, {'type': 'event_callback', 'event': []},
                                   {'type': 'event_callback', 'event': {'type': []}}])
def test_signed_malformed_event_is_rejected_without_a_server_error(client, monkeypatch, payload):
    monkeypatch.setattr(settings, 'slack_signing_secret', SECRET)
    assert _post(client, payload).status_code == 400


def test_channel_join_does_not_schedule_a_message_sync(client, pg_conn, org_id, monkeypatch):
    monkeypatch.setattr(settings, 'slack_signing_secret', SECRET)
    seed_org_connector(pg_conn, org_id, None, 'slack_signal', 'signal',
        config={'channel_id': 'C123'}, credentials={'team_id': 'T999', 'bot_token': 'fake'})
    resp = _post(client, {'type': 'event_callback', 'team_id': 'T999',
        'event': {'type': 'message', 'subtype': 'channel_join', 'channel': 'C123'}})
    assert resp.status_code == 200 and _pending(pg_conn) == set()
