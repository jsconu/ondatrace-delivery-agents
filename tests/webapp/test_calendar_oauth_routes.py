from datetime import datetime, timedelta, timezone

from pmo_agents.encryption import decrypt_text


def _seed_expired_state(pg_conn, user_id, provider="calendar_google", token="expired-token"):
    pg_conn.execute(
        "INSERT INTO oauth_states (token, provider, org_id, project_id, user_id, expires_at) "
        "VALUES (%s, %s, NULL, NULL, %s, %s)",
        (token, provider, user_id, datetime.now(timezone.utc) - timedelta(minutes=1)),
    )


def _initiate_and_get_state(client, pg_conn, provider: str) -> str:
    client.get(f"/calendar/connect/{provider}", follow_redirects=False)
    row = pg_conn.execute(
        "SELECT token FROM oauth_states WHERE provider = %s ORDER BY created_at DESC LIMIT 1",
        (f"calendar_{provider}",),
    ).fetchone()
    return row["token"]


def test_google_connect_creates_null_scoped_state_row_and_redirects(client, pg_conn, test_user):
    resp = client.get("/calendar/connect/google", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("https://calendar.example/oauth/authorize")

    row = pg_conn.execute("SELECT * FROM oauth_states WHERE provider = 'calendar_google'").fetchone()
    assert row is not None
    assert row["org_id"] is None
    assert row["project_id"] is None
    assert str(row["user_id"]) == test_user["id"]


def test_microsoft_connect_creates_state_row(client, pg_conn):
    resp = client.get("/calendar/connect/microsoft", follow_redirects=False)
    assert resp.status_code == 303
    row = pg_conn.execute("SELECT * FROM oauth_states WHERE provider = 'calendar_microsoft'").fetchone()
    assert row is not None


def test_google_callback_success_creates_connection_and_redirects(client, pg_conn, test_user):
    state = _initiate_and_get_state(client, pg_conn, "google")

    resp = client.get(
        "/oauth/calendar/google/callback", params={"code": "fake-code", "state": state}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/calendar?connected=1"

    row = pg_conn.execute(
        "SELECT * FROM user_calendar_connections WHERE user_id = %s AND provider = 'google'", (test_user["id"],)
    ).fetchone()
    assert row is not None
    assert decrypt_text(row["access_token"]) == "fake-access-token"
    assert decrypt_text(row["refresh_token"]) == "fake-refresh-token"
    assert row["provider_account_email"] == "fake-user@example.com"

    # State is consumed -- a replay with the same token now fails.
    replay = client.get("/oauth/calendar/google/callback", params={"code": "fake-code", "state": state})
    assert replay.status_code == 400


def test_microsoft_callback_success_creates_connection(client, pg_conn, test_user):
    state = _initiate_and_get_state(client, pg_conn, "microsoft")

    resp = client.get(
        "/oauth/calendar/microsoft/callback", params={"code": "fake-code", "state": state}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/calendar?connected=1"

    row = pg_conn.execute(
        "SELECT * FROM user_calendar_connections WHERE user_id = %s AND provider = 'microsoft'", (test_user["id"],)
    ).fetchone()
    assert row is not None


def test_google_callback_exchange_failure_redirects_with_error_instead_of_500(
    client, pg_conn, fake_calendar_client,
):
    state = _initiate_and_get_state(client, pg_conn, "google")

    def _boom(code, redirect_uri):
        raise RuntimeError("invalid_grant")

    fake_calendar_client.exchange_code_for_token = _boom

    resp = client.get(
        "/oauth/calendar/google/callback", params={"code": "fake-code", "state": state}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/calendar?error=")

    count = pg_conn.execute("SELECT count(*) AS n FROM user_calendar_connections").fetchone()["n"]
    assert count == 0


def test_google_callback_missing_code_redirects_with_error(client, pg_conn):
    state = _initiate_and_get_state(client, pg_conn, "google")
    resp = client.get("/oauth/calendar/google/callback", params={"state": state}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/calendar?error=")


def test_google_callback_user_denied_consent_redirects_with_error(client, pg_conn):
    state = _initiate_and_get_state(client, pg_conn, "google")
    resp = client.get(
        "/oauth/calendar/google/callback", params={"error": "access_denied", "state": state}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/calendar?error=")


def test_google_callback_missing_state_is_400(client):
    resp = client.get("/oauth/calendar/google/callback", params={"code": "x"})
    assert resp.status_code == 400


def test_google_callback_unknown_state_is_400(client):
    resp = client.get("/oauth/calendar/google/callback", params={"code": "x", "state": "not-a-real-token"})
    assert resp.status_code == 400


def test_google_callback_expired_state_is_400(client, pg_conn, test_user):
    _seed_expired_state(pg_conn, test_user["id"])
    resp = client.get("/oauth/calendar/google/callback", params={"code": "x", "state": "expired-token"})
    assert resp.status_code == 400


def test_google_state_cannot_be_used_against_microsoft_callback(client, pg_conn):
    """provider is part of the consume-on-read WHERE clause -- a state minted for google must
    never be redeemable via the microsoft callback route."""
    state = _initiate_and_get_state(client, pg_conn, "google")
    resp = client.get("/oauth/calendar/microsoft/callback", params={"code": "x", "state": state})
    assert resp.status_code == 400


def test_calendar_settings_page_renders_connections(client, pg_conn, test_user):
    client.get("/calendar/connect/google", follow_redirects=False)
    state = pg_conn.execute(
        "SELECT token FROM oauth_states WHERE provider = 'calendar_google'"
    ).fetchone()["token"]
    client.get("/oauth/calendar/google/callback", params={"code": "x", "state": state})

    resp = client.get("/calendar")
    assert resp.status_code == 200
    assert "Google Calendar" in resp.text
    assert "fake-user@example.com" in resp.text
    assert "Connect Google Calendar" not in resp.text  # already connected, link is hidden
    assert "Connect Microsoft" in resp.text  # not yet connected


def test_calendar_settings_page_empty_state(client):
    resp = client.get("/calendar")
    assert resp.status_code == 200
    assert "No calendar connected yet." in resp.text


def test_calendar_disconnect_removes_the_connection(client, pg_conn, test_user):
    from pmo_agents.calendar_sync.tools import create_connection

    connection_id = create_connection(
        pg_conn, test_user["id"], "google",
        {"access_token": "a", "refresh_token": "r", "expires_in": 3600}, "user@gmail.com",
    )

    resp = client.post(f"/calendar/{connection_id}/disconnect", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/calendar"

    row = pg_conn.execute("SELECT id FROM user_calendar_connections WHERE id = %s", (connection_id,)).fetchone()
    assert row is None



def test_microsoft_transcript_reconsent_is_org_scoped(client, pg_conn, test_user, org_id):
    pg_conn.execute("UPDATE orgs SET meeting_analysis_enabled = true WHERE id = %s", (org_id,))
    resp = client.get(f"/orgs/{org_id}/meetings/connect-microsoft", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("https://calendar.example/oauth/transcripts")

    row = pg_conn.execute(
        "SELECT * FROM oauth_states WHERE provider = 'calendar_microsoft_transcripts'"
    ).fetchone()
    assert str(row["org_id"]) == str(org_id)
    assert str(row["user_id"]) == str(test_user["id"])

    callback = client.get(
        "/oauth/calendar/microsoft/transcripts/callback",
        params={"code": "transcript-code", "state": row["token"]},
        follow_redirects=False,
    )
    assert callback.status_code == 303
    assert callback.headers["location"].startswith(f"/orgs/{org_id}/meetings?notice=")
    connection = pg_conn.execute(
        "SELECT * FROM user_calendar_connections WHERE user_id = %s AND provider = 'microsoft'",
        (test_user["id"],),
    ).fetchone()
    assert connection["transcripts_enabled"] is True
    sync = pg_conn.execute(
        "SELECT enabled FROM meeting_transcript_sync_states WHERE org_id = %s AND connection_id = %s",
        (org_id, connection["id"]),
    ).fetchone()
    assert sync["enabled"] is True


def test_microsoft_transcript_reconsent_requires_org_switch(client, pg_conn, org_id):
    resp = client.get(f"/orgs/{org_id}/meetings/connect-microsoft", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/meetings?error=")
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM oauth_states WHERE provider = 'calendar_microsoft_transcripts'"
    ).fetchone()["n"] == 0


def test_transcript_callback_fails_closed_if_org_switch_turns_off(client, pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET meeting_analysis_enabled = true WHERE id = %s", (org_id,))
    client.get(f"/orgs/{org_id}/meetings/connect-microsoft", follow_redirects=False)
    state = pg_conn.execute(
        "SELECT token FROM oauth_states WHERE provider = 'calendar_microsoft_transcripts'"
    ).fetchone()["token"]
    pg_conn.execute("UPDATE orgs SET meeting_analysis_enabled = false WHERE id = %s", (org_id,))
    resp = client.get(
        "/oauth/calendar/microsoft/transcripts/callback",
        params={"code": "transcript-code", "state": state},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/meetings?error=")
    assert not pg_conn.execute(
        "SELECT 1 FROM user_calendar_connections WHERE provider = 'microsoft' AND transcripts_enabled"
    ).fetchone()
