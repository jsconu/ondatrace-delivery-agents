import pytest

from pmo_agents.connectors.errors import DraftNotApprovedError
from pmo_agents.email_sync.errors import EmailAuthError, ExpiredEmailCursor
from pmo_agents.email_sync.tools import (
    create_connection,
    delete_connection,
    fetch_connection,
    fetch_connections_for_user,
    get_valid_access_token,
    pull_emails_as_signal,
    send_draft_via_email,
    send_email,
)
from pmo_agents.email_sync.base import EmailBatch, EmailMessage
from tests.fixtures.comms_fixtures import seed_comms_draft
from tests.fixtures.email_sync_fixtures import FakeEmailClient
from tests.fixtures.gamification_fixtures import seed_user
from tests.fixtures.portfolio_fixtures import seed_project


def _token_data(expires_in=3600, refresh_token="refresh-1"):
    return {"access_token": "access-1", "refresh_token": refresh_token, "expires_in": expires_in}


def test_create_connection_inserts_and_returns_id(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")

    row = fetch_connection(pg_conn, user_id, connection_id)
    assert row["provider"] == "google"
    assert row["access_token"] == "access-1"
    assert row["refresh_token"] == "refresh-1"
    assert row["provider_account_email"] == "user@gmail.com"
    assert row["token_expires_at"] is not None


def test_create_connection_upserts_on_repeat_connect(pg_conn):
    user_id = seed_user(pg_conn)
    first_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    second_id = create_connection(
        pg_conn, user_id, "google", _token_data(refresh_token="refresh-2"), "user@gmail.com"
    )
    assert first_id == second_id

    connections = fetch_connections_for_user(pg_conn, user_id)
    assert len(connections) == 1
    assert connections[0]["refresh_token"] == "refresh-2"


def test_create_connection_same_user_can_connect_both_providers(pg_conn):
    user_id = seed_user(pg_conn)
    create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    create_connection(pg_conn, user_id, "microsoft", _token_data(), "user@outlook.com")

    connections = fetch_connections_for_user(pg_conn, user_id)
    assert {c["provider"] for c in connections} == {"google", "microsoft"}


def test_delete_connection(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    assert delete_connection(pg_conn, user_id, connection_id) is True
    assert fetch_connection(pg_conn, user_id, connection_id) is None


def test_get_valid_access_token_returns_stored_token_when_not_expired(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeEmailClient()

    token = get_valid_access_token(pg_conn, connection, fake_client)
    assert token == "access-1"
    assert fake_client.refresh_calls == []


def test_get_valid_access_token_refreshes_when_expired(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(expires_in=-10), "user@gmail.com")
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeEmailClient()

    token = get_valid_access_token(pg_conn, connection, fake_client)
    assert token == "fake-refreshed-token"
    assert fake_client.refresh_calls == ["refresh-1"]

    row = fetch_connection(pg_conn, user_id, connection_id)
    assert row["access_token"] == "fake-refreshed-token"


def test_get_valid_access_token_raises_email_auth_error_when_refresh_fails(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(expires_in=-10), "user@gmail.com")
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeEmailClient(should_fail_refresh=True)

    with pytest.raises(EmailAuthError):
        get_valid_access_token(pg_conn, connection, fake_client)


def test_get_valid_access_token_raises_when_no_refresh_token_on_file(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(
        pg_conn, user_id, "google", {"access_token": "access-1", "expires_in": -10}, "user@gmail.com",
    )
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeEmailClient()

    with pytest.raises(EmailAuthError):
        get_valid_access_token(pg_conn, connection, fake_client)


def test_send_email_success_reaches_the_fake_client(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    fake_client = FakeEmailClient()

    result = send_email(pg_conn, user_id, connection_id, fake_client, "to@example.com", "Hi", "Body text")
    assert result == {"sent": True, "external_message_id": "fake-msg-1", "error": None}
    assert fake_client.sent_messages == [{"to": "to@example.com", "subject": "Hi", "body": "Body text"}]


def test_send_email_failure_returns_error_dict_never_raises(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    fake_client = FakeEmailClient(should_fail_send=True)

    result = send_email(pg_conn, user_id, connection_id, fake_client, "to@example.com", "Hi", "Body")
    assert result["sent"] is False
    assert result["error"]


def test_pull_emails_as_signal_writes_inbox_messages(pg_conn, org_id, member_id):
    user_id = member_id
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")

    fake_client = FakeEmailClient()
    from datetime import datetime, timezone

    fake_client.scripted_messages = [
        EmailMessage(
            external_id="msg-1", subject="Kickoff meeting", sender="pm@example.com",
            body="Let's discuss scope.", occurred_at=datetime(2026, 9, 20, tzinfo=timezone.utc),
        ),
    ]
    result = pull_emails_as_signal(pg_conn, org_id, user_id, connection_id, fake_client)
    assert result == {"pulled": 1, "skipped_duplicate": 0}

    row = pg_conn.execute(
        "SELECT source, author, body, external_id, external_source, is_personal, owner_user_id "
        "FROM inbox_messages WHERE org_id = %s", (org_id,)
    ).fetchone()
    assert row["source"] == "google_email"
    assert row["author"] == "pm@example.com"
    assert "Kickoff meeting" in row["body"]
    assert "discuss scope" in row["body"]
    assert row["external_id"] == "msg-1"
    assert row["external_source"] == str(connection_id)
    assert row["is_personal"] is True
    assert str(row["owner_user_id"]) == str(user_id)


def test_pull_emails_as_signal_dedupes_on_repeat_pull(pg_conn, org_id, member_id):
    from datetime import datetime, timezone

    user_id = member_id
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")

    fake_client = FakeEmailClient()
    fake_client.scripted_messages = [
        EmailMessage(
            external_id="msg-1", subject="Kickoff", sender=None, body="",
            occurred_at=datetime(2026, 9, 20, tzinfo=timezone.utc),
        ),
    ]
    pull_emails_as_signal(pg_conn, org_id, user_id, connection_id, fake_client)
    result = pull_emails_as_signal(pg_conn, org_id, user_id, connection_id, fake_client)

    assert result == {"pulled": 0, "skipped_duplicate": 1}
    count = pg_conn.execute("SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s", (org_id,)).fetchone()
    assert count["n"] == 1


def test_pull_emails_as_signal_updates_last_synced_at(pg_conn, org_id, member_id):
    user_id = member_id
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    fake_client = FakeEmailClient()

    pull_emails_as_signal(pg_conn, org_id, user_id, connection_id, fake_client)

    row = fetch_connection(pg_conn, user_id, connection_id)
    assert row["last_synced_at"] is not None


def test_send_draft_via_email_rejects_non_approved_draft(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    project_id = seed_project(pg_conn, org_id, "Website Redesign")
    draft_id = seed_comms_draft(pg_conn, project_id=project_id, approval_status="draft")

    with pytest.raises(DraftNotApprovedError):
        send_draft_via_email(
            pg_conn, org_id, draft_id, user_id, connection_id, FakeEmailClient(), "to@example.com",
        )


def test_send_draft_via_email_success_writes_delivery_row_with_null_org_connector_id(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    project_id = seed_project(pg_conn, org_id, "Website Redesign")
    draft_id = seed_comms_draft(
        pg_conn, project_id=project_id, audience="internal_team", draft_text="Status update.",
        approval_status="approved",
    )
    fake_client = FakeEmailClient()

    result = send_draft_via_email(pg_conn, org_id, draft_id, user_id, connection_id, fake_client, "to@example.com")
    assert result["sent"] is True
    assert result["external_message_id"] == "fake-msg-1"

    assert fake_client.sent_messages[0]["subject"] == "pmo-agents update -- internal team"
    assert fake_client.sent_messages[0]["body"] == "Status update."

    delivery = pg_conn.execute(
        "SELECT org_connector_id, connector_type, channel, delivery_status FROM comms_deliveries WHERE draft_id = %s",
        (draft_id,),
    ).fetchone()
    assert delivery["org_connector_id"] is None
    assert delivery["connector_type"] == "google_email"
    assert delivery["channel"] == "to@example.com"
    assert delivery["delivery_status"] == "sent"


def test_send_draft_via_email_failure_still_writes_a_failed_delivery_row(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    project_id = seed_project(pg_conn, org_id, "Website Redesign")
    draft_id = seed_comms_draft(pg_conn, project_id=project_id, approval_status="approved")
    fake_client = FakeEmailClient(should_fail_send=True)

    result = send_draft_via_email(pg_conn, org_id, draft_id, user_id, connection_id, fake_client, "to@example.com")
    assert result["sent"] is False
    assert result["error"]

    delivery = pg_conn.execute(
        "SELECT delivery_status, error_detail FROM comms_deliveries WHERE draft_id = %s", (draft_id,)
    ).fetchone()
    assert delivery["delivery_status"] == "failed"
    assert delivery["error_detail"]



def test_gmail_evidence_link_selects_the_connected_account(pg_conn, org_id, member_id):
    from datetime import datetime, timezone

    connection_id = create_connection(
        pg_conn, member_id, "google", _token_data(), "person+pm@example.com",
    )
    fake_client = FakeEmailClient()
    fake_client.scripted_messages = [
        EmailMessage(
            external_id="msg/id+=", subject="Decision", sender="lead@example.com",
            body="Approved.", occurred_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
        ),
    ]
    pull_emails_as_signal(pg_conn, org_id, member_id, connection_id, fake_client)
    row = pg_conn.execute(
        "SELECT source_url FROM inbox_messages WHERE org_id = %s AND external_id = %s",
        (org_id, "msg/id+="),
    ).fetchone()
    assert row["source_url"] == (
        "https://mail.google.com/mail/u/?authuser=person%2Bpm%40example.com#all/msg%2Fid%2B%3D"
    )


def test_provider_native_email_link_wins_over_constructed_gmail_link(pg_conn, org_id, member_id):
    from datetime import datetime, timezone

    connection_id = create_connection(pg_conn, member_id, "google", _token_data(), "person@example.com")
    fake_client = FakeEmailClient()
    fake_client.scripted_messages = [
        EmailMessage(
            external_id="msg-1", subject="Decision", sender=None, body="Approved.",
            occurred_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
            source_url="https://mail.google.com/mail/u/0/#inbox/provider-link",
        ),
    ]
    pull_emails_as_signal(pg_conn, org_id, member_id, connection_id, fake_client)
    row = pg_conn.execute(
        "SELECT source_url FROM inbox_messages WHERE org_id = %s AND external_id = 'msg-1'", (org_id,),
    ).fetchone()
    assert row["source_url"] == "https://mail.google.com/mail/u/0/#inbox/provider-link"



def test_expired_incremental_cursor_replays_without_advancing_completed_watermark(pg_conn, org_id, member_id):
    from datetime import datetime, timezone

    class RecoveringChangesClient(FakeEmailClient):
        def __init__(self):
            super().__init__()
            self.change_calls = []

        def list_changes_batch(self, access_token, since, checkpoint=None, completed_state=None):
            self.change_calls.append((checkpoint, completed_state))
            call = len(self.change_calls)
            if call == 1:
                return EmailBatch([], completed_state={"delta_url": "prior"})
            if call == 2:
                assert checkpoint is None
                assert completed_state == {"delta_url": "prior"}
                raise ExpiredEmailCursor("provider delta expired")
            assert checkpoint == {"kind": "bootstrap"}
            # The old completed cursor is still supplied durably, but bootstrap tells the provider
            # adapter to ignore it and replay.
            assert completed_state == {"delta_url": "prior"}
            return EmailBatch([
                EmailMessage(
                    external_id="replayed-old", subject="Old dated, newly replayed",
                    sender="pm@example.com", body="Still evidence.",
                    occurred_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
                ),
            ], completed_state={"delta_url": "next"})

    connection_id = create_connection(
        pg_conn, member_id, "microsoft", _token_data(), "user@work.example",
    )
    client = RecoveringChangesClient()

    first = pull_emails_as_signal(pg_conn, org_id, member_id, connection_id, client)
    assert first["sync_complete"] is True

    expired = pull_emails_as_signal(pg_conn, org_id, member_id, connection_id, client)
    assert expired["cursor_restarted"] is True
    assert expired["pulled"] == 0
    assert len(client.change_calls) == 2  # no second provider call in the failed invocation

    state = pg_conn.execute(
        "SELECT checkpoint, completed_provider_state FROM email_signal_sync_states "
        "WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()
    assert state["checkpoint"] is not None
    assert state["completed_provider_state"] is not None

    replay = pull_emails_as_signal(pg_conn, org_id, member_id, connection_id, client)
    assert replay == {"pulled": 1, "skipped_duplicate": 0, "sync_complete": True}
    assert len(client.change_calls) == 3
    message = pg_conn.execute(
        "SELECT body FROM inbox_messages WHERE org_id = %s AND external_id = 'replayed-old'",
        (org_id,),
    ).fetchone()
    assert "Still evidence" in message["body"]
