"""Teams channels connect through Microsoft sign-in, a channel picker, and renewable tokens."""
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from pmo_agents.connectors.base import ExternalComm, SignalBatch
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.registry import CONNECTOR_FACTORIES
from webapp.deps import get_teams_oauth_client
from webapp.main import app

CHANNELS = [
    {"team_id": "team-1", "team_name": "Delivery", "channel_id": "19:abc@thread", "channel_name": "Acme rollout"},
    {"team_id": "team-1", "team_name": "Delivery", "channel_id": "19:def@thread", "channel_name": "General"},
]


class FakeTeamsOAuth:
    configured = True

    def __init__(self):
        self.refreshes = 0
        self.listed_with = []

    def build_authorize_url(self, state, redirect_uri):
        return f"https://login.example/authorize?state={state}"

    def exchange_code_for_token(self, code, redirect_uri):
        return {"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 3600}

    def refresh_access_token(self, refresh_token):
        self.refreshes += 1
        return {"access_token": f"access-{self.refreshes + 1}", "refresh_token": f"refresh-{self.refreshes + 1}",
                "expires_in": 3600}

    def list_channels(self, access_token):
        self.listed_with.append(access_token)
        return CHANNELS


class FakeTeamsChannel:
    seen = []

    def __init__(self, config, credentials):
        FakeTeamsChannel.seen.append((config, credentials))

    def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
        return SignalBatch([ExternalComm("root/reply@2026-10-01T02:00:00Z", "Engineering Lead",
                                         "Authentication moved to the November sprint.",
                                         datetime(2026, 10, 1, 2, tzinfo=timezone.utc),
                                         source_url="https://teams.microsoft.com/l/message/reply")])


@pytest.fixture
def oauth():
    fake = FakeTeamsOAuth()
    app.dependency_overrides[get_teams_oauth_client] = lambda: fake
    yield fake
    app.dependency_overrides.pop(get_teams_oauth_client, None)


def _sign_in(client, org_id):
    start = client.get(f"/orgs/{org_id}/sources/teams/oauth", follow_redirects=False)
    assert start.status_code == 303
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    return client.get(f"/oauth/teams/callback?code=abc&state={state}", follow_redirects=False)


def _connector(pg_conn, org_id):
    from pmo_agents.connectors.tools import fetch_connector_row
    row = pg_conn.execute(
        "SELECT id FROM org_connectors WHERE org_id = %s AND connector_type = 'teams_signal'", (org_id,),
    ).fetchone()
    return fetch_connector_row(pg_conn, org_id, str(row["id"])) if row else None


def test_sign_in_then_pick_a_channel_reads_it_as_personal_evidence(client, pg_conn, org_id, test_user, oauth, monkeypatch):
    monkeypatch.setitem(CONNECTOR_FACTORIES, "teams_signal", FakeTeamsChannel)
    assert f"/orgs/{org_id}/sources/teams/connect" in client.get(f"/orgs/{org_id}/sources").text
    assert "Sign in with Microsoft" in client.get(f"/orgs/{org_id}/sources/teams/connect").text

    callback = _sign_in(client, org_id)

    pending = _connector(pg_conn, org_id)
    assert not pending["enabled"] and pending["config"] == {"owner_user_id": test_user["id"], "auth_mode": "oauth"}
    assert pending["credentials"]["refresh_token"] == "refresh-1"
    raw = pg_conn.execute("SELECT credentials::text AS c FROM org_connectors WHERE id = %s", (pending["id"],)).fetchone()
    assert "refresh-1" not in raw["c"]  # stored encrypted
    picker_url = callback.headers["location"]
    assert picker_url == f"/orgs/{org_id}/sources/teams/{pending['id']}/channel"
    assert "Choose a channel" in client.get(f"/orgs/{org_id}/sources").text
    picker = client.get(picker_url)
    assert "Delivery" in picker.text and "Acme rollout" in picker.text

    done = client.post(picker_url, data={"channel": "team-1|19:abc@thread"}, follow_redirects=False)

    assert done.status_code == 303 and done.headers["location"].endswith("#organize-signals")
    assert "Connected Delivery · Acme rollout and read 1 new channel signal." in client.get(done.headers["location"]).text
    row = _connector(pg_conn, org_id)
    assert row["enabled"] and row["config"]["channel_id"] == "19:abc@thread"
    assert row["config"]["team_name"] == "Delivery" and row["config"]["channel_name"] == "Acme rollout"
    evidence = pg_conn.execute(
        "SELECT * FROM inbox_messages WHERE org_id = %s AND source = 'teams_signal'", (org_id,),
    ).fetchone()
    assert evidence["is_personal"] and str(evidence["owner_user_id"]) == test_user["id"]
    assert evidence["source_url"] == "https://teams.microsoft.com/l/message/reply"


def test_only_a_channel_microsoft_listed_can_be_chosen(client, pg_conn, org_id, oauth, monkeypatch):
    monkeypatch.setitem(CONNECTOR_FACTORIES, "teams_signal", FakeTeamsChannel)
    picker_url = _sign_in(client, org_id).headers["location"]
    response = client.post(picker_url, data={"channel": "other-team|19:secret@thread"}, follow_redirects=False)
    assert "error=" in response.headers["location"]
    assert not _connector(pg_conn, org_id)["enabled"]


def test_a_failed_first_read_leaves_the_connection_switched_off(client, pg_conn, org_id, oauth, monkeypatch):
    class Broken(FakeTeamsChannel):
        def pull_comms_batch(self, *args, **kwargs):
            raise ConnectorError("provider secret detail")

    monkeypatch.setitem(CONNECTOR_FACTORIES, "teams_signal", Broken)
    picker_url = _sign_in(client, org_id).headers["location"]
    response = client.post(picker_url, data={"channel": "team-1|19:abc@thread"}, follow_redirects=False)
    assert "error=" in response.headers["location"] and "provider" not in response.headers["location"]
    row = _connector(pg_conn, org_id)
    assert not row["enabled"] and "channel_id" not in row["config"]


def test_admin_approval_needed_is_explained(client, pg_conn, org_id, oauth):
    start = client.get(f"/orgs/{org_id}/sources/teams/oauth", follow_redirects=False)
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    response = client.get(
        f"/oauth/teams/callback?state={state}&error=consent_required&error_description=AADSTS65001",
        follow_redirects=False,
    )
    assert "administrator" in client.get(response.headers["location"]).text
    assert _connector(pg_conn, org_id) is None


def test_not_set_up_on_this_site(client, org_id):
    class NotConfigured(FakeTeamsOAuth):
        configured = False

    app.dependency_overrides[get_teams_oauth_client] = NotConfigured
    try:
        assert "set up on this Ondatrace site yet" in client.get(f"/orgs/{org_id}/sources/teams/connect").text
        response = client.get(f"/orgs/{org_id}/sources/teams/oauth", follow_redirects=False)
        assert response.headers["location"].startswith(f"/orgs/{org_id}/sources/teams/connect?error=")
    finally:
        app.dependency_overrides.pop(get_teams_oauth_client, None)


def test_someone_else_cannot_finish_or_see_your_channel_list(member_client, pg_conn, org_id, test_user, oauth):
    from pmo_agents.connectors.tools import create_org_connector
    # A Teams sign-in another member (test_user) started and hasn't finished.
    cid = create_org_connector(pg_conn, org_id, None, "teams_signal", "signal",
                               config={"owner_user_id": test_user["id"], "auth_mode": "oauth"},
                               credentials={"access_token": "a", "refresh_token": "r"}, enabled=False)
    picker_url = f"/orgs/{org_id}/sources/teams/{cid}/channel"
    assert member_client.get(picker_url).status_code == 404
    assert member_client.post(picker_url, data={"channel": "team-1|19:abc@thread"}).status_code == 404
    assert member_client.get(f"/orgs/{org_id}/sources/teams/not-a-uuid/channel").status_code == 404
    assert oauth.listed_with == []


def test_an_expiring_token_is_renewed_before_reading(pg_conn, org_id, member_id, monkeypatch):
    from pmo_agents.connectors.signal_sync import sync_native_signals
    from pmo_agents.connectors.tools import create_org_connector, fetch_connector_row

    FakeTeamsChannel.seen = []
    monkeypatch.setitem(CONNECTOR_FACTORIES, "teams_signal", FakeTeamsChannel)
    soon = (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()
    cid = create_org_connector(
        pg_conn, org_id, None, "teams_signal", "signal",
        config={"owner_user_id": member_id, "auth_mode": "oauth", "team_id": "t", "channel_id": "c"},
        credentials={"access_token": "old", "refresh_token": "refresh-1", "expires_at": soon},
    )
    oauth = FakeTeamsOAuth()
    sync_native_signals(pg_conn, org_id, cid, teams_oauth_client=oauth)

    assert oauth.refreshes == 1 and FakeTeamsChannel.seen[-1][1]["access_token"] == "access-2"
    saved = fetch_connector_row(pg_conn, org_id, cid)["credentials"]
    assert saved["access_token"] == "access-2" and saved["refresh_token"] == "refresh-2"


def test_a_rejected_token_is_renewed_once_and_retried(pg_conn, org_id, member_id, monkeypatch):
    from pmo_agents.connectors.read_http import ExpiredSignalAuth
    from pmo_agents.connectors.signal_sync import sync_native_signals
    from pmo_agents.connectors.tools import create_org_connector

    class RejectsOldToken(FakeTeamsChannel):
        def __init__(self, config, credentials):
            self.token = credentials["access_token"]

        def pull_comms_batch(self, *args, **kwargs):
            if self.token == "revoked":
                raise ExpiredSignalAuth("401")
            return super().pull_comms_batch()

    monkeypatch.setitem(CONNECTOR_FACTORIES, "teams_signal", RejectsOldToken)
    later = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    cid = create_org_connector(
        pg_conn, org_id, None, "teams_signal", "signal",
        config={"owner_user_id": member_id, "auth_mode": "oauth", "team_id": "t", "channel_id": "c"},
        credentials={"access_token": "revoked", "refresh_token": "refresh-1", "expires_at": later},
    )
    oauth = FakeTeamsOAuth()
    assert sync_native_signals(pg_conn, org_id, cid, teams_oauth_client=oauth)["messages_created"] == 1
    assert oauth.refreshes == 1


def test_a_pasted_token_without_renewal_asks_to_reconnect(pg_conn, org_id, member_id, monkeypatch):
    from pmo_agents.connectors.read_http import ExpiredSignalAuth
    from pmo_agents.connectors.signal_sync import sync_native_signals
    from pmo_agents.connectors.tools import create_org_connector

    class Rejects(FakeTeamsChannel):
        def pull_comms_batch(self, *args, **kwargs):
            raise ExpiredSignalAuth("401")

    monkeypatch.setitem(CONNECTOR_FACTORIES, "teams_signal", Rejects)
    cid = create_org_connector(pg_conn, org_id, None, "teams_signal", "signal",
                               config={"owner_user_id": member_id, "team_id": "t", "channel_id": "c"},
                               credentials={"access_token": "pasted"})
    with pytest.raises(ConnectorError):
        sync_native_signals(pg_conn, org_id, cid, teams_oauth_client=FakeTeamsOAuth())
