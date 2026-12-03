"""Connection CRUD, token-refresh logic, and the two on-demand entry points (push milestones out
to a user's connected calendars, pull calendar events in as candidate project signals). No HTTP
calls of its own -- those live in the client modules (google_client.py/microsoft_client.py); this
module is pure DB + orchestration logic, fully testable against FakeCalendarClient.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from cryptography.fernet import InvalidToken

from pmo_agents.calendar_sync.base import CalendarClient
from pmo_agents.calendar_sync.errors import CalendarAuthError, CalendarEventNotFoundError
from pmo_agents.connectors.base import ExternalComm
from pmo_agents.connectors.tools import insert_inbox_message_from_external
from pmo_agents import personal_connections
from pmo_agents.encryption import decrypt_text

_EXPIRY_BUFFER = timedelta(seconds=60)


def _expires_at_from(token_data: dict) -> datetime | None:
    expires_in = token_data.get("expires_in")
    if expires_in is None:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))


def _decrypt_token(value: str | None) -> str | None:
    """Own copy per this codebase's per-module norm (mirrors the existing _jsonb/_json_default
    duplication convention). Falls back to the raw value on InvalidToken -- a legacy row stored
    before encryption existed, not yet migrated (see scripts/encrypt_existing_credentials.py) --
    but still lets a genuinely missing ENCRYPTION_KEY raise loudly via decrypt_text itself."""
    if value is None:
        return None
    try:
        return decrypt_text(value)
    except InvalidToken:
        return value


def _decrypt_connection_row(row: dict) -> dict:
    row["access_token"] = _decrypt_token(row["access_token"])
    row["refresh_token"] = _decrypt_token(row["refresh_token"])
    return row


def _drop_transcript_paging(conn, connection_id: str) -> None:
    # Graph nextLinks are account-specific. Preserve historical meeting evidence, never unfinished paging.
    conn.execute("UPDATE meeting_transcript_sync_states SET checkpoint = NULL WHERE connection_id = %s",
                 (connection_id,))


_STORE = personal_connections.Store("user_calendar_connections", CalendarAuthError, _drop_transcript_paging)


def create_connection(
    conn, user_id: str, provider: str, token_data: dict, account_email: str | None,
    *, transcripts_enabled: bool = False,
) -> str:
    """Upsert one personal calendar connection and invalidate provider paging on account change."""
    return personal_connections.save(conn, _STORE, user_id, provider, token_data, account_email,
                                     columns={"transcripts_enabled": transcripts_enabled})


def fetch_connections_for_user(conn, user_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM user_calendar_connections WHERE user_id = %s ORDER BY provider", (user_id,)
    ).fetchall()
    return [_decrypt_connection_row(dict(r)) for r in rows]


def fetch_signal_connections_for_user(conn, org_id: str, user_id: str) -> list[dict]:
    """Presentation-safe calendar metadata for one member inside one organization.

    Unlike fetch_connections_for_user this never decrypts or selects OAuth credentials. Transcript
    paging state is exposed only as a boolean; the encrypted Graph nextLink never enters web context.
    """
    return [
        dict(row)
        for row in conn.execute(
            "SELECT c.id, c.provider, c.provider_account_email, c.transcripts_enabled, "
            "COALESCE(s.enabled, false) AS transcript_sync_enabled, "
            "(COALESCE(s.enabled, false) AND s.checkpoint IS NOT NULL) AS transcript_import_in_progress, "
            "s.last_synced_at AS transcript_last_synced_at "
            "FROM user_calendar_connections c "
            "LEFT JOIN meeting_transcript_sync_states s "
            "ON s.connection_id = c.id AND s.org_id = %s "
            "WHERE c.user_id = %s "
            "AND EXISTS (SELECT 1 FROM user_orgs uo WHERE uo.org_id = %s AND uo.user_id = c.user_id) "
            "ORDER BY c.provider",
            (org_id, user_id, org_id),
        ).fetchall()
    ]


def fetch_connection(conn, user_id: str, connection_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM user_calendar_connections WHERE id = %s AND user_id = %s",
        (connection_id, user_id),
    ).fetchone()
    return _decrypt_connection_row(dict(row)) if row is not None else None


def delete_connection(conn, user_id: str, connection_id: str) -> bool:
    result = conn.execute(
        "DELETE FROM user_calendar_connections WHERE id = %s AND user_id = %s",
        (connection_id, user_id),
    )
    return result.rowcount > 0


def get_valid_access_token(conn, connection: dict, calendar_client: CalendarClient) -> str:
    """A valid token for this calendar connection (personal_connections). A connection that also
    reads Teams transcripts is renewed with the transcript scopes it was granted."""
    transcript_refresh = (getattr(calendar_client, "refresh_transcript_access_token", None)
                          if connection.get("transcripts_enabled") else None)
    return personal_connections.valid_access_token(conn, _STORE, connection,
                                                   transcript_refresh or calendar_client.refresh_access_token)


def push_project_milestones(conn, user_id: str, project_id: str, calendar_client_factory: dict) -> dict:
    """calendar_client_factory: dict[str, CalendarClient] keyed by provider -- the test/DI seam.
    Every one of the user's connections gets every one of the project's real-dated milestones
    pushed: a re-push updates the existing event (via the milestone_calendar_events join table)
    rather than creating a duplicate; if the stored event was deleted externally (update_event
    raises CalendarEventNotFoundError), falls back to creating a fresh one and updates the join
    row's id in place. One connection's auth failure, or one milestone's push failure, is caught
    into `errors` and never aborts the rest of the run -- mirrors dispatch_specialist's own
    per-item failure tolerance."""
    from pmo_agents.status_agent.tools import fetch_milestones

    milestones = [m for m in fetch_milestones(conn, project_id) if m.get("target_date")]
    connections = fetch_connections_for_user(conn, user_id)

    pushed = 0
    updated = 0
    errors: dict[str, str] = {}

    for connection in connections:
        provider = connection["provider"]
        calendar_client = calendar_client_factory.get(provider)
        if calendar_client is None:
            continue
        try:
            access_token = get_valid_access_token(conn, connection, calendar_client)
        except CalendarAuthError as exc:
            errors[provider] = str(exc)
            continue

        for milestone in milestones:
            title = milestone.get("name") or "(untitled milestone)"
            try:
                existing = conn.execute(
                    "SELECT id, external_event_id FROM milestone_calendar_events "
                    "WHERE milestone_id = %s AND user_calendar_connection_id = %s",
                    (milestone["id"], connection["id"]),
                ).fetchone()

                if existing is None:
                    new_event_id = calendar_client.create_event(access_token, title, milestone["target_date"])
                    conn.execute(
                        "INSERT INTO milestone_calendar_events "
                        "(milestone_id, user_calendar_connection_id, external_event_id) VALUES (%s, %s, %s)",
                        (milestone["id"], connection["id"], new_event_id),
                    )
                    pushed += 1
                else:
                    try:
                        calendar_client.update_event(
                            access_token, existing["external_event_id"], title, milestone["target_date"],
                        )
                        updated += 1
                    except CalendarEventNotFoundError:
                        new_event_id = calendar_client.create_event(access_token, title, milestone["target_date"])
                        conn.execute(
                            "UPDATE milestone_calendar_events SET external_event_id = %s, pushed_at = now() "
                            "WHERE id = %s",
                            (new_event_id, existing["id"]),
                        )
                        pushed += 1
            except Exception as exc:  # noqa: BLE001
                errors[f"{provider}:{milestone['id']}"] = str(exc)

    return {"pushed": pushed, "updated": updated, "errors": errors}


def pull_calendar_events_as_signal(
    conn, org_id: str, user_id: str, connection_id: str, calendar_client: CalendarClient,
) -> dict:
    """get_valid_access_token, list_upcoming_events(since=connection's own last_synced_at), maps
    each CalendarEvent into an ExternalComm and calls connectors.tools.insert_inbox_message_from_
    external directly -- reuses the EXISTING, already-idempotent function rather than duplicating
    it (external_source is "deliberately plain text, not an FK" per that function's own design, so
    passing this connection's id there is a legitimate reuse, not a hack). The already-gated
    scan_inbox_for_project_signals is what turns these into real suggestions later; this function
    only ever writes to inbox_messages."""
    connection = fetch_connection(conn, user_id, connection_id)
    if connection is None:
        raise ValueError("no such calendar connection for this user")

    from pmo_agents import pilot_setup
    if not pilot_setup.read_allowed(conn, org_id, pilot_setup.personal_type(connection['provider'], 'calendar')):
        return pilot_setup.skipped_read()

    access_token = get_valid_access_token(conn, connection, calendar_client)
    events = calendar_client.list_upcoming_events(access_token, connection.get("last_synced_at"))

    pulled = 0
    skipped_duplicate = 0
    for event in events:
        body = event.title
        if event.description:
            body = f"{event.title}\n\n{event.description}"
        external_comm = ExternalComm(
            external_id=event.external_id, source_url=event.source_url,
            author=event.organizer,
            body=body,
            occurred_at=datetime(
                event.start_date.year, event.start_date.month, event.start_date.day, tzinfo=timezone.utc,
            ),
        )
        message_id = insert_inbox_message_from_external(
            conn, org_id, str(connection_id), f"{connection['provider']}_calendar", external_comm,
            owner_user_id=str(user_id),
        )
        if message_id is not None:
            pulled += 1
        else:
            skipped_duplicate += 1

    conn.execute("UPDATE user_calendar_connections SET last_synced_at = now() WHERE id = %s", (connection_id,))
    return {"pulled": pulled, "skipped_duplicate": skipped_duplicate}



def enable_transcript_sync(conn, org_id: str, user_id: str, connection_id: str) -> None:
    """Bind one transcript-capable personal Microsoft connection to one org.

    This is deliberately separate from the OAuth scope bit on the connection: a user can belong to
    multiple orgs, and transcript evidence must never spill into all of them just because the same
    Microsoft account is connected once.
    """
    row = conn.execute(
        "SELECT c.id FROM user_calendar_connections c "
        "JOIN user_orgs uo ON uo.user_id = c.user_id AND uo.org_id = %s "
        "WHERE c.id = %s AND c.user_id = %s AND c.provider = 'microsoft' AND c.transcripts_enabled",
        (org_id, connection_id, user_id),
    ).fetchone()
    if row is None:
        raise ValueError("that Microsoft calendar connection is not transcript-enabled for this user")
    conn.execute(
        "INSERT INTO meeting_transcript_sync_states (org_id, connection_id, enabled) "
        "VALUES (%s, %s, true) ON CONFLICT (org_id, connection_id) "
        "DO UPDATE SET enabled = true, checkpoint = NULL",
        (org_id, connection_id),
    )


def disable_transcript_sync(conn, org_id: str, user_id: str, connection_id: str) -> None:
    result = conn.execute(
        "UPDATE meeting_transcript_sync_states s SET enabled = false "
        "FROM user_calendar_connections c "
        "WHERE s.org_id = %s AND s.connection_id = %s AND c.id = s.connection_id AND c.user_id = %s",
        (org_id, connection_id, user_id),
    )
    if result.rowcount == 0:
        raise ValueError("transcript sync is not enabled for that connection and organization")


def _teams_token(conn, user_id, connection_id, calendar_client):
    connection = fetch_connection(conn, user_id, connection_id)
    if connection is None:
        raise ValueError("no such calendar connection for this user")
    return get_valid_access_token(conn, connection, calendar_client)


def _teams_source():
    from pmo_agents.meeting_platforms.tools import TranscriptSource
    return TranscriptSource(
        state_table="meeting_transcript_sync_states",
        state_query="SELECT s.*, c.provider, c.provider_account_email FROM meeting_transcript_sync_states s "
                    "JOIN user_calendar_connections c ON c.id = s.connection_id "
                    "JOIN user_orgs uo ON uo.org_id = s.org_id AND uo.user_id = c.user_id "
                    "WHERE s.org_id = %s AND s.connection_id = %s AND c.user_id = %s AND s.enabled "
                    "AND c.provider = 'microsoft' AND c.transcripts_enabled FOR UPDATE OF s",
        access_token=_teams_token,
        read_batch=lambda client, token, checkpoint, now: client.list_recent_transcripts_batch(
            token, None, checkpoint, now=now),
        source=lambda state: "teams",
    )


def pull_microsoft_transcripts(
    conn, org_id: str, user_id: str, connection_id: str, calendar_client,
    *, require_pending: bool = False, now: datetime | None = None,
) -> dict:
    """One bounded Teams transcript batch into meeting_records: the same pull as Zoom, Webex and
    Google Meet (meeting_platforms.tools.pull), reading through the Microsoft calendar connection."""
    from pmo_agents.meeting_platforms.tools import pull
    return pull(conn, _teams_source(), org_id, user_id, connection_id, calendar_client,
                require_pending=require_pending, now=now)

