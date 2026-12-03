from datetime import datetime, timedelta, timezone

from pmo_agents.encryption import decrypt_credentials_dict
from tests.fixtures.portfolio_fixtures import seed_project


def _seed_expired_state(pg_conn, org_id, project_id, user_id, token="expired-token"):
    pg_conn.execute(
        "INSERT INTO oauth_states (token, provider, org_id, project_id, user_id, expires_at) "
        "VALUES (%s, 'slack', %s, %s, %s, %s)",
        (token, org_id, project_id, user_id, datetime.now(timezone.utc) - timedelta(minutes=1)),
    )


def test_slack_connect_creates_state_row_and_redirects_to_slack(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")

    resp = client.get(
        f"/orgs/{org_id}/projects/{project_id}/connectors/slack/connect", follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("https://slack.example/oauth/v2/authorize")

    row = pg_conn.execute("SELECT * FROM oauth_states WHERE provider = 'slack'").fetchone()
    assert row is not None
    assert str(row["org_id"]) == org_id
    assert str(row["project_id"]) == project_id


def test_slack_connect_bogus_project_id_404s(client, org_id):
    resp = client.get(
        f"/orgs/{org_id}/projects/00000000-0000-0000-0000-000000000000/connectors/slack/connect",
    )
    assert resp.status_code == 404


def _initiate_and_get_state(client, pg_conn, org_id, project_id) -> str:
    client.get(f"/orgs/{org_id}/projects/{project_id}/connectors/slack/connect", follow_redirects=False)
    row = pg_conn.execute(
        "SELECT token FROM oauth_states WHERE org_id = %s AND project_id = %s", (org_id, project_id),
    ).fetchone()
    return row["token"]


def test_slack_callback_success_creates_disabled_connector_and_redirects_to_choose_channel(
    client, pg_conn, org_id,
):
    project_id = seed_project(pg_conn, org_id, "Project One")
    state = _initiate_and_get_state(client, pg_conn, org_id, project_id)

    resp = client.get(
        "/oauth/slack/callback", params={"code": "fake-code", "state": state}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert f"/orgs/{org_id}/projects/{project_id}/connectors/" in resp.headers["location"]
    assert resp.headers["location"].endswith("/slack/choose-channel")

    row = pg_conn.execute(
        "SELECT * FROM org_connectors WHERE org_id = %s AND connector_type = 'slack_comms'", (org_id,)
    ).fetchone()
    assert row is not None
    assert row["enabled"] is False
    credentials = decrypt_credentials_dict(row["credentials"])
    assert credentials["bot_token"] == "xoxb-fake-token"
    assert credentials["team_name"] == "Fake Team"

    # State is consumed -- a replay with the same token now fails.
    replay = client.get("/oauth/slack/callback", params={"code": "fake-code", "state": state})
    assert replay.status_code == 400


def test_slack_callback_exchange_failure_redirects_with_error_instead_of_500(
    client, pg_conn, org_id, fake_slack_client,
):
    project_id = seed_project(pg_conn, org_id, "Project One")
    state = _initiate_and_get_state(client, pg_conn, org_id, project_id)

    def _boom(code, redirect_uri):
        raise RuntimeError("invalid_code")

    fake_slack_client.exchange_code_for_token = _boom

    resp = client.get(
        "/oauth/slack/callback", params={"code": "fake-code", "state": state}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/projects/{project_id}/connectors?error=")

    count = pg_conn.execute("SELECT count(*) AS n FROM org_connectors").fetchone()["n"]
    assert count == 0


def test_slack_callback_missing_code_redirects_with_error_to_the_recovered_project(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    state = _initiate_and_get_state(client, pg_conn, org_id, project_id)

    resp = client.get("/oauth/slack/callback", params={"state": state}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/projects/{project_id}/connectors?error=")

    count = pg_conn.execute("SELECT count(*) AS n FROM org_connectors").fetchone()["n"]
    assert count == 0


def test_slack_callback_user_denied_consent_redirects_with_error(client, pg_conn, org_id):
    project_id = seed_project(pg_conn, org_id, "Project One")
    state = _initiate_and_get_state(client, pg_conn, org_id, project_id)

    resp = client.get(
        "/oauth/slack/callback", params={"error": "access_denied", "state": state}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/projects/{project_id}/connectors?error=")


def test_slack_callback_missing_state_is_400(client):
    resp = client.get("/oauth/slack/callback", params={"code": "x"})
    assert resp.status_code == 400


def test_slack_callback_unknown_state_is_400(client):
    resp = client.get("/oauth/slack/callback", params={"code": "x", "state": "not-a-real-token"})
    assert resp.status_code == 400


def test_slack_callback_expired_state_is_400(client, pg_conn, org_id, test_user):
    project_id = seed_project(pg_conn, org_id, "Project One")
    _seed_expired_state(pg_conn, org_id, project_id, test_user["id"])

    resp = client.get("/oauth/slack/callback", params={"code": "x", "state": "expired-token"})
    assert resp.status_code == 400


def test_slack_choose_channel_get_renders_scripted_channels(client, pg_conn, org_id):
    from pmo_agents.connectors.tools import create_org_connector

    project_id = seed_project(pg_conn, org_id, "Project One")
    connector_id = create_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        credentials={"bot_token": "xoxb-fake"}, enabled=False,
    )

    resp = client.get(f"/orgs/{org_id}/projects/{project_id}/connectors/{connector_id}/slack/choose-channel")
    assert resp.status_code == 200
    assert "general" in resp.text
    assert "random" in resp.text


def test_slack_choose_channel_post_sets_config_and_enables(client, pg_conn, org_id):
    from pmo_agents.connectors.tools import create_org_connector

    project_id = seed_project(pg_conn, org_id, "Project One")
    connector_id = create_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        credentials={"bot_token": "xoxb-fake"}, enabled=False,
    )

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/connectors/{connector_id}/slack/choose-channel",
        data={"channel_id": "C_GENERAL"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/projects/{project_id}/connectors"

    row = pg_conn.execute("SELECT * FROM org_connectors WHERE id = %s", (connector_id,)).fetchone()
    assert row["enabled"] is True
    assert row["config"]["channel_id"] == "C_GENERAL"
    assert row["config"]["channel_name"] == "general"  # resolved server-side, not client-supplied


def test_slack_choose_channel_post_no_channel_selected_shows_error(client, pg_conn, org_id):
    from pmo_agents.connectors.tools import create_org_connector

    project_id = seed_project(pg_conn, org_id, "Project One")
    connector_id = create_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        credentials={"bot_token": "xoxb-fake"}, enabled=False,
    )

    resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/connectors/{connector_id}/slack/choose-channel",
        data={}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]

    row = pg_conn.execute("SELECT enabled FROM org_connectors WHERE id = %s", (connector_id,)).fetchone()
    assert row["enabled"] is False


# --- Org-level ("signal") connector flow (Phase 51) ---


def test_slack_connect_signal_creates_null_project_state_row(client, pg_conn, org_id):
    resp = client.get(f"/orgs/{org_id}/connectors/slack/connect-signal", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("https://slack.example/oauth/v2/authorize")

    row = pg_conn.execute(
        "SELECT * FROM oauth_states WHERE provider = 'slack' AND org_id = %s", (org_id,)
    ).fetchone()
    assert row is not None
    assert row["project_id"] is None


def test_slack_callback_signal_creates_org_level_connector_and_redirects_to_suggestions(client, pg_conn, org_id):
    client.get(f"/orgs/{org_id}/connectors/slack/connect-signal", follow_redirects=False)
    state = pg_conn.execute(
        "SELECT token FROM oauth_states WHERE org_id = %s AND project_id IS NULL", (org_id,)
    ).fetchone()["token"]

    resp = client.get(
        "/oauth/slack/callback", params={"code": "fake-code", "state": state}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/connectors/{_last_connector_id(pg_conn)}/slack/choose-channel"

    row = pg_conn.execute(
        "SELECT * FROM org_connectors WHERE org_id = %s AND connector_type = 'slack_signal'", (org_id,)
    ).fetchone()
    assert row is not None
    assert row["project_id"] is None
    assert row["category"] == "signal"
    assert row["enabled"] is False


def _last_connector_id(pg_conn) -> str:
    row = pg_conn.execute("SELECT id FROM org_connectors ORDER BY created_at DESC LIMIT 1").fetchone()
    return str(row["id"])


def test_slack_callback_signal_failure_redirects_to_suggestions_not_a_project(client, pg_conn, org_id, fake_slack_client):
    client.get(f"/orgs/{org_id}/connectors/slack/connect-signal", follow_redirects=False)
    state = pg_conn.execute(
        "SELECT token FROM oauth_states WHERE org_id = %s AND project_id IS NULL", (org_id,)
    ).fetchone()["token"]

    def _boom(code, redirect_uri):
        raise RuntimeError("invalid_code")

    fake_slack_client.exchange_code_for_token = _boom

    resp = client.get(
        "/oauth/slack/callback", params={"code": "fake-code", "state": state}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/getting-started?error=")

    count = pg_conn.execute("SELECT count(*) AS n FROM org_connectors").fetchone()["n"]
    assert count == 0


def test_slack_choose_channel_signal_get_and_post(client, pg_conn, org_id):
    from pmo_agents.connectors.tools import create_org_connector

    connector_id = create_org_connector(
        pg_conn, org_id, None, "slack_signal", "signal",
        credentials={"bot_token": "xoxb-fake"}, enabled=False,
    )

    get_resp = client.get(f"/orgs/{org_id}/connectors/{connector_id}/slack/choose-channel")
    assert get_resp.status_code == 200
    assert "general" in get_resp.text

    post_resp = client.post(
        f"/orgs/{org_id}/connectors/{connector_id}/slack/choose-channel",
        data={"channel_id": "C_GENERAL"}, follow_redirects=False,
    )
    assert post_resp.status_code == 303
    assert post_resp.headers["location"] == f"/orgs/{org_id}/getting-started"

    row = pg_conn.execute("SELECT * FROM org_connectors WHERE id = %s", (connector_id,)).fetchone()
    assert row["enabled"] is True
    assert row["config"]["channel_id"] == "C_GENERAL"


def test_slack_choose_channel_signal_route_404s_for_a_project_scoped_connector(client, pg_conn, org_id):
    from pmo_agents.connectors.tools import create_org_connector

    project_id = seed_project(pg_conn, org_id, "Project One")
    connector_id = create_org_connector(
        pg_conn, org_id, project_id, "slack_comms", "comms",
        credentials={"bot_token": "xoxb-fake"}, enabled=False,
    )

    resp = client.get(f"/orgs/{org_id}/connectors/{connector_id}/slack/choose-channel")
    assert resp.status_code == 404


def test_disconnect_org_level_connector_removes_it(client, pg_conn, org_id):
    from pmo_agents.connectors.tools import create_org_connector

    connector_id = create_org_connector(pg_conn, org_id, None, "slack_signal", "signal", enabled=True)

    resp = client.post(f"/orgs/{org_id}/connectors/{connector_id}/disconnect", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/getting-started"

    row = pg_conn.execute("SELECT id FROM org_connectors WHERE id = %s", (connector_id,)).fetchone()
    assert row is None


def test_disconnect_org_level_connector_never_touches_a_project_scoped_row(client, pg_conn, org_id):
    from pmo_agents.connectors.tools import create_org_connector

    project_id = seed_project(pg_conn, org_id, "Project One")
    connector_id = create_org_connector(pg_conn, org_id, project_id, "slack_comms", "comms", enabled=True)

    resp = client.post(f"/orgs/{org_id}/connectors/{connector_id}/disconnect", follow_redirects=False)
    assert resp.status_code == 303

    row = pg_conn.execute("SELECT id FROM org_connectors WHERE id = %s", (connector_id,)).fetchone()
    assert row is not None  # untouched -- that disconnect route only ever matches project_id IS NULL


def test_a_plain_member_gets_403_on_the_org_level_signal_connect_route(member_client, org_id):
    """The org-level ('signal') Slack connector is Owner-only (Phase 56); the project-scoped
    slack_connect route is untouched -- that one stays require_org_access."""
    assert member_client.get(f"/orgs/{org_id}/connectors/slack/connect-signal").status_code == 403


def test_slack_choose_channel_shows_a_message_when_slack_refuses(client, pg_conn, org_id, fake_slack_client, monkeypatch):
    from pmo_agents.connectors.errors import SlackApiError
    from pmo_agents.connectors.tools import create_org_connector

    def refuse(bot_token, include_private=False):
        raise SlackApiError("Slack API call failed: 'missing_scope'")

    monkeypatch.setattr(fake_slack_client, "list_channels", refuse)
    connector_id = create_org_connector(
        pg_conn, org_id, None, "slack_signal", "signal",
        credentials={"bot_token": "xoxb-fake"}, enabled=False,
    )
    resp = client.get(f"/orgs/{org_id}/connectors/{connector_id}/slack/choose-channel")
    assert resp.status_code == 200
    assert "Slack wouldn&#39;t list this workspace&#39;s channels" in resp.text


def _with_private_channel(fake_slack_client):
    fake_slack_client.scripted_channels = [
        {"id": "C_GENERAL", "name": "general"},
        {"id": "G_LAUNCH", "name": "launch-team", "is_private": True},
    ]


def test_private_channels_are_offered_only_for_the_organization_wide_source(client, pg_conn, org_id, fake_slack_client):
    from pmo_agents.connectors.tools import create_org_connector

    _with_private_channel(fake_slack_client)
    signal_id = create_org_connector(pg_conn, org_id, None, "slack_signal", "signal",
                                     credentials={"bot_token": "xoxb-fake"}, enabled=False)
    page = client.get(f"/orgs/{org_id}/connectors/{signal_id}/slack/choose-channel").text
    assert "launch-team" in page and "members only" in page

    project_id = seed_project(pg_conn, org_id, "Project One")
    comms_id = create_org_connector(pg_conn, org_id, project_id, "slack_comms", "comms",
                                    credentials={"bot_token": "xoxb-fake"}, enabled=False)
    page = client.get(f"/orgs/{org_id}/projects/{project_id}/connectors/{comms_id}/slack/choose-channel").text
    assert "general" in page and "launch-team" not in page


def test_choosing_a_private_channel_records_it(client, pg_conn, org_id, fake_slack_client):
    from pmo_agents.connectors.tools import create_org_connector

    _with_private_channel(fake_slack_client)
    fake_slack_client.scripted_members = {"G_LAUNCH": set()}
    signal_id = create_org_connector(pg_conn, org_id, None, "slack_signal", "signal",
                                     credentials={"bot_token": "xoxb-fake"}, enabled=False)
    resp = client.post(f"/orgs/{org_id}/connectors/{signal_id}/slack/choose-channel",
                       data={"channel_id": "G_LAUNCH"}, follow_redirects=False)
    assert resp.status_code == 303 and "getting-started" in resp.headers["location"]
    row = pg_conn.execute("SELECT config, enabled FROM org_connectors WHERE id = %s", (signal_id,)).fetchone()
    assert row["enabled"] and row["config"]["is_private"] is True and row["config"]["channel_name"] == "launch-team"


def test_private_channel_is_refused_when_its_members_cant_be_read(client, pg_conn, org_id, fake_slack_client):
    from pmo_agents.connectors.tools import create_org_connector

    _with_private_channel(fake_slack_client)
    fake_slack_client.member_lookup_error = "missing_scope"
    signal_id = create_org_connector(pg_conn, org_id, None, "slack_signal", "signal",
                                     credentials={"bot_token": "xoxb-fake"}, enabled=False)
    resp = client.post(f"/orgs/{org_id}/connectors/{signal_id}/slack/choose-channel",
                       data={"channel_id": "G_LAUNCH"}, follow_redirects=False)
    assert "error=" in resp.headers["location"]
    assert not pg_conn.execute("SELECT enabled FROM org_connectors WHERE id = %s", (signal_id,)).fetchone()["enabled"]


def _slack_channels(pg_conn, org_id):
    rows = pg_conn.execute(
        "SELECT config FROM org_connectors WHERE org_id = %s AND connector_type = 'slack_signal' AND enabled",
        (org_id,)).fetchall()
    return sorted(r["config"]["channel_id"] for r in rows)


def test_several_channels_become_one_connection_each(client, pg_conn, org_id, fake_slack_client):
    from pmo_agents.connectors.tools import create_org_connector

    _with_private_channel(fake_slack_client)
    fake_slack_client.scripted_channels.append({"id": "C_RANDOM", "name": "random"})
    fake_slack_client.scripted_members = {"G_LAUNCH": set()}
    signal_id = create_org_connector(pg_conn, org_id, None, "slack_signal", "signal",
                                     credentials={"bot_token": "xoxb-fake", "team_id": "T1"}, enabled=False)
    resp = client.post(f"/orgs/{org_id}/connectors/{signal_id}/slack/choose-channel",
                       data={"channel_id": ["C_GENERAL", "G_LAUNCH"]}, follow_redirects=False)
    assert resp.status_code == 303 and "error=" not in resp.headers["location"]
    assert _slack_channels(pg_conn, org_id) == ["C_GENERAL", "G_LAUNCH"]

    # Reopening the picker shows them as connected; choosing one again doesn't duplicate it.
    page = client.get(f"/orgs/{org_id}/connectors/{signal_id}/slack/choose-channel").text
    assert page.count("Connected</span>") == 2
    client.post(f"/orgs/{org_id}/connectors/{signal_id}/slack/choose-channel",
                data={"channel_id": ["C_GENERAL", "C_RANDOM"]}, follow_redirects=False)
    assert _slack_channels(pg_conn, org_id) == ["C_GENERAL", "C_RANDOM", "G_LAUNCH"]


def test_one_refused_private_channel_doesnt_stop_the_others(client, pg_conn, org_id, fake_slack_client):
    from pmo_agents.connectors.tools import create_org_connector

    _with_private_channel(fake_slack_client)
    fake_slack_client.member_lookup_error = "missing_scope"
    signal_id = create_org_connector(pg_conn, org_id, None, "slack_signal", "signal",
                                     credentials={"bot_token": "xoxb-fake", "team_id": "T1"}, enabled=False)
    resp = client.post(f"/orgs/{org_id}/connectors/{signal_id}/slack/choose-channel",
                       data={"channel_id": ["G_LAUNCH", "C_GENERAL"]}, follow_redirects=False)
    assert "error=" in resp.headers["location"] and "launch-team" in resp.headers["location"]
    assert _slack_channels(pg_conn, org_id) == ["C_GENERAL"]
    assert pg_conn.execute("SELECT count(*) AS n FROM org_connectors WHERE org_id = %s AND connector_type = 'slack_signal'",
                           (org_id,)).fetchone()["n"] == 1  # no half-made connection left behind


def test_removing_a_public_channel_keeps_what_it_sent(client, pg_conn, org_id):
    from pmo_agents.connectors.tools import create_org_connector

    connector_id = create_org_connector(pg_conn, org_id, None, "slack_signal", "signal",
                                        config={"channel_id": "C1", "channel_name": "general"}, enabled=True)
    mid = pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, external_id, external_source) "
        "VALUES (%s, 'slack_signal', 'U1', 'hello', '1.1', %s) RETURNING id", (org_id, connector_id)).fetchone()["id"]
    assert "Remove #general" in client.get(f"/orgs/{org_id}/sources/slack").text

    resp = client.post(f"/orgs/{org_id}/connectors/{connector_id}/disconnect", data={"back": "sources"},
                       follow_redirects=False)
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/sources?message=")
    assert pg_conn.execute("SELECT id FROM org_connectors WHERE id = %s", (connector_id,)).fetchone() is None
    assert pg_conn.execute("SELECT access_mode FROM inbox_messages WHERE id = %s", (mid,)).fetchone()["access_mode"] == "org"


def test_removing_a_private_channel_hides_what_it_sent(client, pg_conn, org_id, test_user):
    from pmo_agents.connectors.tools import create_org_connector
    from pmo_agents.source_access import can_read_messages

    connector_id = create_org_connector(pg_conn, org_id, None, "slack_signal", "signal",
                                        config={"channel_id": "G1", "channel_name": "launch-team", "is_private": True},
                                        enabled=True)
    mid = str(pg_conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body, external_id, external_source, access_mode) "
        "VALUES (%s, 'slack_signal', 'U1', 'secret plan', '1.1', %s, 'restricted') RETURNING id",
        (org_id, connector_id)).fetchone()["id"])
    pg_conn.execute("INSERT INTO source_access_grants (org_id, message_id, user_id) VALUES (%s, %s, %s)",
                    (org_id, mid, test_user["id"]))
    assert can_read_messages(pg_conn, org_id, test_user["id"], [mid])

    client.post(f"/orgs/{org_id}/connectors/{connector_id}/disconnect", data={"back": "sources"})
    assert not can_read_messages(pg_conn, org_id, test_user["id"], [mid])

