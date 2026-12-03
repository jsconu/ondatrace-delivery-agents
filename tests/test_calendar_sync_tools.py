from datetime import date, datetime, timedelta, timezone
import json

import pytest

from pmo_agents.calendar_sync.errors import CalendarAuthError
from pmo_agents.calendar_sync.tools import (
    create_connection,
    delete_connection,
    fetch_connection,
    fetch_connections_for_user,
    fetch_signal_connections_for_user,
    get_valid_access_token,
    pull_calendar_events_as_signal,
    enable_transcript_sync,
    disable_transcript_sync,
    pull_microsoft_transcripts,
    push_project_milestones,
)
from pmo_agents.calendar_sync.base import CalendarEvent, MeetingTranscript, TranscriptBatch
from pmo_agents.encryption import decrypt_text
from tests.fixtures.calendar_fixtures import FakeCalendarClient
from tests.fixtures.gamification_fixtures import seed_user
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.status_fixtures import seed_milestone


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


def test_source_metadata_never_decrypts_credentials_and_only_exposes_transcript_progress(
    pg_conn, org_id, member_id,
):
    connection_id = create_connection(
        pg_conn, member_id, "microsoft", _token_data(), "owner@work.example",
        transcripts_enabled=True,
    )
    enable_transcript_sync(pg_conn, org_id, member_id, connection_id)
    pg_conn.execute(
        "UPDATE meeting_transcript_sync_states SET checkpoint = %s "
        "WHERE org_id = %s AND connection_id = %s",
        ("encrypted-secret-provider-nextlink", org_id, connection_id),
    )

    rows = fetch_signal_connections_for_user(pg_conn, org_id, member_id)
    assert len(rows) == 1
    row = rows[0]
    assert row["provider"] == "microsoft"
    assert row["provider_account_email"] == "owner@work.example"
    assert row["transcript_sync_enabled"] is True
    assert row["transcript_import_in_progress"] is True
    assert not {"access_token", "refresh_token", "checkpoint"} & set(row)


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
    fake_client = FakeCalendarClient()

    token = get_valid_access_token(pg_conn, connection, fake_client)
    assert token == "access-1"
    assert fake_client.refresh_calls == []


def test_get_valid_access_token_refreshes_when_expired(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(expires_in=-10), "user@gmail.com")
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeCalendarClient()

    token = get_valid_access_token(pg_conn, connection, fake_client)
    assert token == "fake-refreshed-token"
    assert fake_client.refresh_calls == ["refresh-1"]

    row = fetch_connection(pg_conn, user_id, connection_id)
    assert row["access_token"] == "fake-refreshed-token"


def test_get_valid_access_token_raises_calendar_auth_error_when_refresh_fails(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(expires_in=-10), "user@gmail.com")
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeCalendarClient(should_fail_refresh=True)

    with pytest.raises(CalendarAuthError):
        get_valid_access_token(pg_conn, connection, fake_client)


def test_get_valid_access_token_raises_when_no_refresh_token_on_file(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(
        pg_conn, user_id, "google", {"access_token": "access-1", "expires_in": -10}, "user@gmail.com",
    )
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeCalendarClient()

    with pytest.raises(CalendarAuthError):
        get_valid_access_token(pg_conn, connection, fake_client)


def test_push_project_milestones_creates_one_event_per_dated_milestone(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    project_id = seed_project(pg_conn, org_id, "Website Redesign")
    seed_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 10, 15))
    seed_milestone(pg_conn, project_id, "No date yet", target_date=None)

    fake_client = FakeCalendarClient()
    result = push_project_milestones(pg_conn, user_id, project_id, {"google": fake_client})

    assert result["pushed"] == 1
    assert result["updated"] == 0
    assert result["errors"] == {}
    assert len(fake_client.created_events) == 1
    assert fake_client.created_events[0]["title"] == "Launch"
    assert fake_client.created_events[0]["date"] == date(2026, 10, 15)

    join_row = pg_conn.execute("SELECT count(*) AS n FROM milestone_calendar_events").fetchone()
    assert join_row["n"] == 1


def test_push_project_milestones_second_call_updates_existing_event_not_duplicate(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    project_id = seed_project(pg_conn, org_id, "Website Redesign")
    seed_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 10, 15))

    fake_client = FakeCalendarClient()
    push_project_milestones(pg_conn, user_id, project_id, {"google": fake_client})
    result = push_project_milestones(pg_conn, user_id, project_id, {"google": fake_client})

    assert result["pushed"] == 0
    assert result["updated"] == 1
    assert len(fake_client.created_events) == 1  # still just the one from the first call
    assert len(fake_client.updated_events) == 1

    join_row = pg_conn.execute("SELECT count(*) AS n FROM milestone_calendar_events").fetchone()
    assert join_row["n"] == 1  # no duplicate row


def test_push_project_milestones_falls_back_to_create_when_event_was_deleted_externally(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    project_id = seed_project(pg_conn, org_id, "Website Redesign")
    seed_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 10, 15))

    push_project_milestones(pg_conn, user_id, project_id, {"google": FakeCalendarClient()})

    # Simulate the user deleting the event on the provider side -- update_event now 404s.
    failing_client = FakeCalendarClient(should_fail_update=True)
    result = push_project_milestones(pg_conn, user_id, project_id, {"google": failing_client})

    assert result["pushed"] == 1  # the fallback create, not an update
    assert result["updated"] == 0
    assert len(failing_client.created_events) == 1

    join_row = pg_conn.execute(
        "SELECT external_event_id FROM milestone_calendar_events"
    ).fetchone()
    assert join_row["external_event_id"] == failing_client.created_events[0]["id"]


def test_push_project_milestones_one_connections_auth_failure_does_not_abort_the_run(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    create_connection(pg_conn, user_id, "google", _token_data(expires_in=-10), "user@gmail.com")
    create_connection(pg_conn, user_id, "microsoft", _token_data(), "user@outlook.com")
    project_id = seed_project(pg_conn, org_id, "Website Redesign")
    seed_milestone(pg_conn, project_id, "Launch", target_date=date(2026, 10, 15))

    failing_google = FakeCalendarClient(should_fail_refresh=True)
    working_microsoft = FakeCalendarClient()
    result = push_project_milestones(
        pg_conn, user_id, project_id, {"google": failing_google, "microsoft": working_microsoft}
    )

    assert "google" in result["errors"]
    assert result["pushed"] == 1  # microsoft still succeeded
    assert len(working_microsoft.created_events) == 1


def test_pull_calendar_events_as_signal_writes_inbox_messages(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")

    fake_client = FakeCalendarClient()
    fake_client.scripted_events = [
        CalendarEvent(
            external_id="evt-1", title="Kickoff meeting", start_date=date(2026, 9, 20),
            organizer="pm@example.com", description="Discuss scope",
        ),
    ]
    result = pull_calendar_events_as_signal(pg_conn, org_id, user_id, connection_id, fake_client)
    assert result == {"pulled": 1, "skipped_duplicate": 0}

    row = pg_conn.execute(
        "SELECT source, author, body, external_id, external_source, is_personal, owner_user_id "
        "FROM inbox_messages WHERE org_id = %s", (org_id,)
    ).fetchone()
    assert row["source"] == "google_calendar"
    assert row["author"] == "pm@example.com"
    assert "Kickoff meeting" in row["body"]
    assert "Discuss scope" in row["body"]
    assert row["external_id"] == "evt-1"
    assert row["external_source"] == str(connection_id)
    assert row["is_personal"] is True
    assert str(row["owner_user_id"]) == str(user_id)


def test_pull_calendar_events_as_signal_dedupes_on_repeat_pull(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")

    fake_client = FakeCalendarClient()
    fake_client.scripted_events = [
        CalendarEvent(external_id="evt-1", title="Kickoff", start_date=date(2026, 9, 20)),
    ]
    pull_calendar_events_as_signal(pg_conn, org_id, user_id, connection_id, fake_client)
    result = pull_calendar_events_as_signal(pg_conn, org_id, user_id, connection_id, fake_client)

    assert result == {"pulled": 0, "skipped_duplicate": 1}
    count = pg_conn.execute("SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s", (org_id,)).fetchone()
    assert count["n"] == 1


def test_pull_calendar_events_as_signal_updates_last_synced_at(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    fake_client = FakeCalendarClient()

    pull_calendar_events_as_signal(pg_conn, org_id, user_id, connection_id, fake_client)

    row = fetch_connection(pg_conn, user_id, connection_id)
    assert row["last_synced_at"] is not None



def test_transcript_consent_is_explicit_and_regular_reconnect_revokes_it(pg_conn, org_id):
    user_id = seed_user(pg_conn)
    pg_conn.execute("INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (org_id, user_id))
    connection_id = create_connection(
        pg_conn, user_id, "microsoft", _token_data(), "user@work.example", transcripts_enabled=True,
    )
    assert fetch_connection(pg_conn, user_id, connection_id)["transcripts_enabled"] is True
    enable_transcript_sync(pg_conn, org_id, user_id, connection_id)
    state = pg_conn.execute(
        "SELECT enabled FROM meeting_transcript_sync_states WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()
    assert state["enabled"] is True

    # A normal calendar reconnect requests only the ordinary calendar scopes, so it must not retain
    # the old transcript-consent bit.
    create_connection(pg_conn, user_id, "microsoft", _token_data(), "user@work.example")
    assert fetch_connection(pg_conn, user_id, connection_id)["transcripts_enabled"] is False


def test_transcript_sync_is_bound_to_one_org_and_stages_idempotent_meetings(pg_conn, org_id):
    from pmo_agents.meeting_agent.tools import set_meeting_analysis_enabled

    user_id = seed_user(pg_conn)
    pg_conn.execute("INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (org_id, user_id))
    other_org = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other transcript org') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)", (other_org, user_id))
    set_meeting_analysis_enabled(pg_conn, org_id, True)
    set_meeting_analysis_enabled(pg_conn, other_org, True)

    connection_id = create_connection(
        pg_conn, user_id, "microsoft", _token_data(), "user@work.example", transcripts_enabled=True,
    )
    enable_transcript_sync(pg_conn, org_id, user_id, connection_id)
    client = FakeCalendarClient()
    client.scripted_transcripts = [
        MeetingTranscript(
            external_id="meeting-1:transcript-1", title="Atlas steering",
            occurred_at=datetime(2026, 10, 1, 15, tzinfo=timezone.utc),
            text="Pat: The launch date moved to October 20.", attendees=[{"email": "pat@example.com"}],
            source_url="https://teams.microsoft.com/l/meetup-join/abc",
        )
    ]

    first = pull_microsoft_transcripts(pg_conn, org_id, user_id, connection_id, client)
    second = pull_microsoft_transcripts(pg_conn, org_id, user_id, connection_id, client)
    assert first == {"pulled": 1, "skipped_duplicate": 0, "sync_complete": True}
    assert second == {"pulled": 0, "skipped_duplicate": 1, "sync_complete": True}
    row = pg_conn.execute(
        "SELECT source, title, transcript_text, attendees, owner_user_id, source_url FROM meeting_records WHERE org_id = %s", (org_id,)
    ).fetchone()
    assert row["source"] == "teams"
    assert row["title"] == "Atlas steering"
    assert "launch date moved" in row["transcript_text"]
    assert row["attendees"][0]["email"] == "pat@example.com"
    assert str(row["owner_user_id"]) == str(user_id)
    assert row["source_url"] == "https://teams.microsoft.com/l/meetup-join/abc"
    assert not pg_conn.execute("SELECT 1 FROM meeting_records WHERE org_id = %s", (other_org,)).fetchone()


def test_transcript_sync_honors_org_switch_and_user_disable(pg_conn, org_id):
    from pmo_agents.meeting_agent.tools import set_meeting_analysis_enabled

    user_id = seed_user(pg_conn)
    pg_conn.execute("INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (org_id, user_id))
    connection_id = create_connection(
        pg_conn, user_id, "microsoft", _token_data(), "user@work.example", transcripts_enabled=True,
    )
    enable_transcript_sync(pg_conn, org_id, user_id, connection_id)
    client = FakeCalendarClient()

    assert pull_microsoft_transcripts(pg_conn, org_id, user_id, connection_id, client)["skipped"] == "meeting_analysis_disabled"
    set_meeting_analysis_enabled(pg_conn, org_id, True)
    disable_transcript_sync(pg_conn, org_id, user_id, connection_id)
    assert pull_microsoft_transcripts(pg_conn, org_id, user_id, connection_id, client)["skipped"] == "transcript_sync_not_enabled"


def test_transcript_enabled_connection_refreshes_with_expanded_scopes(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(
        pg_conn, user_id, "microsoft", _token_data(expires_in=-10), "user@work.example",
        transcripts_enabled=True,
    )
    connection = fetch_connection(pg_conn, user_id, connection_id)
    client = FakeCalendarClient()
    token = get_valid_access_token(pg_conn, connection, client)
    assert token == "fake-transcript-refreshed"
    assert client.transcript_refresh_calls == ["refresh-1"]
    assert client.refresh_calls == []



def test_transcript_sync_uses_rolling_lookback_not_last_sync_cursor(pg_conn, org_id):
    from pmo_agents.meeting_agent.tools import set_meeting_analysis_enabled

    user_id = seed_user(pg_conn)
    pg_conn.execute("INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING", (org_id, user_id))
    set_meeting_analysis_enabled(pg_conn, org_id, True)
    connection_id = create_connection(
        pg_conn, user_id, "microsoft", _token_data(), "user@work.example", transcripts_enabled=True,
    )
    enable_transcript_sync(pg_conn, org_id, user_id, connection_id)
    pg_conn.execute(
        "UPDATE meeting_transcript_sync_states SET last_synced_at = now() - interval '15 minutes' "
        "WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    )
    client = FakeCalendarClient()
    pull_microsoft_transcripts(pg_conn, org_id, user_id, connection_id, client)
    assert len(client.transcript_list_calls) == 1
    assert client.transcript_list_calls[0][0] is None


class _PagedTranscriptClient(FakeCalendarClient):
    def __init__(self):
        super().__init__()
        self.batch_calls = []

    def list_recent_transcripts_batch(self, access_token, since, checkpoint=None, *, now=None, max_pages=3):
        self.batch_calls.append((access_token, since, checkpoint, now, max_pages))
        artifact = MeetingTranscript(
            external_id="meeting:first" if checkpoint is None else "meeting:second",
            title="Program steering",
            occurred_at=datetime(2026, 10, 1, 14, tzinfo=timezone.utc),
            text="Morgan: The release is blocked.",
            attendees=[],
            source_url="https://teams.microsoft.com/l/meetup-join/abc",
        )
        if checkpoint is None:
            return TranscriptBatch(
                [artifact],
                {"kind": "calendar_view", "url": "https://graph.microsoft.com/v1.0/me/calendarView?$skip=150",
                 "seen": ["page-1", "page-2", "page-3"]},
            )
        return TranscriptBatch([artifact])


def _transcript_setup(pg_conn, org_id, email="paged@work.example"):
    from pmo_agents.meeting_agent.tools import set_meeting_analysis_enabled

    user_id = seed_user(pg_conn)
    pg_conn.execute(
        "INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
        (org_id, user_id),
    )
    set_meeting_analysis_enabled(pg_conn, org_id, True)
    connection_id = create_connection(
        pg_conn, user_id, "microsoft", _token_data(), email, transcripts_enabled=True,
    )
    enable_transcript_sync(pg_conn, org_id, user_id, connection_id)
    return user_id, connection_id


def test_transcript_sync_persists_encrypted_progress_and_resumes_fixed_window(pg_conn, org_id):
    user_id, connection_id = _transcript_setup(pg_conn, org_id)
    client = _PagedTranscriptClient()

    first = pull_microsoft_transcripts(pg_conn, org_id, user_id, connection_id, client)
    assert first == {"pulled": 1, "skipped_duplicate": 0, "sync_complete": False}

    state = pg_conn.execute(
        "SELECT * FROM meeting_transcript_sync_states WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()
    assert state["last_synced_at"] is None
    assert state["checkpoint"] and "$skip=150" not in state["checkpoint"]
    progress = json.loads(decrypt_text(state["checkpoint"]))
    assert progress["scope"] == [org_id, connection_id, user_id, "paged@work.example"]
    assert progress["provider"]["url"].endswith("$skip=150")

    second = pull_microsoft_transcripts(
        pg_conn, org_id, user_id, connection_id, client, require_pending=True,
    )
    assert second == {"pulled": 1, "skipped_duplicate": 0, "sync_complete": True}
    state = pg_conn.execute(
        "SELECT * FROM meeting_transcript_sync_states WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()
    assert state["checkpoint"] is None and state["last_synced_at"] is not None
    assert client.batch_calls[0][3] == client.batch_calls[1][3]
    assert client.batch_calls[1][2]["url"].endswith("$skip=150")

    rows = pg_conn.execute(
        "SELECT external_id, owner_user_id FROM meeting_records WHERE org_id = %s ORDER BY external_id",
        (org_id,),
    ).fetchall()
    assert [row["external_id"] for row in rows] == ["meeting:first", "meeting:second"]
    assert all(str(row["owner_user_id"]) == user_id for row in rows)


def test_transcript_progress_cannot_be_copied_to_another_org(pg_conn, org_id):
    from pmo_agents.meeting_agent.tools import set_meeting_analysis_enabled

    user_id, connection_id = _transcript_setup(pg_conn, org_id, "scope@work.example")
    client = _PagedTranscriptClient()
    pull_microsoft_transcripts(pg_conn, org_id, user_id, connection_id, client)
    saved = pg_conn.execute(
        "SELECT checkpoint FROM meeting_transcript_sync_states WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()["checkpoint"]

    other_org = str(pg_conn.execute(
        "INSERT INTO orgs (name) VALUES ('Other transcript progress') RETURNING id"
    ).fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)", (other_org, user_id))
    set_meeting_analysis_enabled(pg_conn, other_org, True)
    enable_transcript_sync(pg_conn, other_org, user_id, connection_id)
    pg_conn.execute(
        "UPDATE meeting_transcript_sync_states SET checkpoint = %s WHERE org_id = %s AND connection_id = %s",
        (saved, other_org, connection_id),
    )
    before = len(client.batch_calls)
    with pytest.raises(ValueError, match="does not belong"):
        pull_microsoft_transcripts(pg_conn, other_org, user_id, connection_id, client)
    assert len(client.batch_calls) == before


def test_calendar_account_change_discards_unfinished_transcript_cursor(pg_conn, org_id):
    user_id, connection_id = _transcript_setup(pg_conn, org_id, "first@work.example")
    client = _PagedTranscriptClient()
    pull_microsoft_transcripts(pg_conn, org_id, user_id, connection_id, client)
    assert pg_conn.execute(
        "SELECT checkpoint IS NOT NULL AS pending FROM meeting_transcript_sync_states "
        "WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()["pending"]

    assert create_connection(
        pg_conn, user_id, "microsoft", _token_data(refresh_token="new-refresh"),
        "second@work.example", transcripts_enabled=True,
    ) == connection_id
    assert pg_conn.execute(
        "SELECT checkpoint FROM meeting_transcript_sync_states WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()["checkpoint"] is None


def test_unknown_calendar_account_identity_discards_unfinished_transcript_cursor(pg_conn, org_id):
    user_id, connection_id = _transcript_setup(pg_conn, org_id, "known@work.example")
    client = _PagedTranscriptClient()
    pull_microsoft_transcripts(pg_conn, org_id, user_id, connection_id, client)
    assert pg_conn.execute(
        "SELECT checkpoint IS NOT NULL AS pending FROM meeting_transcript_sync_states "
        "WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()["pending"]

    assert create_connection(
        pg_conn, user_id, "microsoft", _token_data(refresh_token="unknown-refresh"),
        None, transcripts_enabled=True,
    ) == connection_id
    assert pg_conn.execute(
        "SELECT checkpoint FROM meeting_transcript_sync_states WHERE org_id = %s AND connection_id = %s",
        (org_id, connection_id),
    ).fetchone()["checkpoint"] is None

