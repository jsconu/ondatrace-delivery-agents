"""Meeting platform connections in the database: encrypted tokens, the per-organization opt-in, and the
bounded, resumable transcript pull, which Teams (calendar_sync) goes through too: a connection is personal, a transcript is staged once per organization that opted in, as a
personal source of the person who connected it, and paging state is encrypted and bound to that
organization, person and account."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from cryptography.fernet import InvalidToken

from pmo_agents import paging_checkpoint, personal_connections
from pmo_agents.encryption import decrypt_text
from pmo_agents.meeting_platforms.base import PROVIDERS, MeetingPlatformAuthError

_EXPIRY_BUFFER = timedelta(seconds=60)


def _expires_at(token_data: dict) -> datetime | None:
    seconds = token_data.get("expires_in")
    return datetime.now(timezone.utc) + timedelta(seconds=int(seconds)) if seconds is not None else None


def _decrypt(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return decrypt_text(value)
    except InvalidToken:
        return value


def _drop_paging(conn, connection_id: str) -> None:
    # Unfinished paging belongs to the old account; staged meetings stay.
    conn.execute("UPDATE meeting_platform_sync_states SET checkpoint = NULL WHERE connection_id = %s", (connection_id,))


_STORE = personal_connections.Store("meeting_platform_connections", MeetingPlatformAuthError, _drop_paging)


def create_connection(conn, user_id: str, provider: str, token_data: dict, account_email: str | None) -> str:
    """Store one person's connection to a meeting platform (personal_connections)."""
    if provider not in PROVIDERS:
        raise ValueError(f"unknown meeting platform {provider!r}")
    return personal_connections.save(conn, _STORE, user_id, provider, token_data, account_email)


def fetch_connection(conn, user_id: str, connection_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM meeting_platform_connections WHERE id = %s AND user_id = %s",
                       (connection_id, user_id)).fetchone()
    if row is None:
        return None
    row = dict(row)
    row["access_token"], row["refresh_token"] = _decrypt(row["access_token"]), _decrypt(row["refresh_token"])
    return row


def delete_connection(conn, user_id: str, connection_id: str) -> bool:
    """Forget the connection everywhere (its sync states go with it); meetings already staged stay,
    each still personal to this person."""
    return conn.execute("DELETE FROM meeting_platform_connections WHERE id = %s AND user_id = %s",
                        (connection_id, user_id)).rowcount > 0


def enable_sync(conn, org_id: str, user_id: str, connection_id: str) -> None:
    """Let this organization use the person's connection -- and only this one."""
    if conn.execute(
            "SELECT 1 FROM meeting_platform_connections c JOIN user_orgs uo ON uo.user_id = c.user_id AND uo.org_id = %s "
            "WHERE c.id = %s AND c.user_id = %s", (org_id, connection_id, user_id)).fetchone() is None:
        raise ValueError("that meeting connection doesn't belong to this person in this organization")
    conn.execute(
        "INSERT INTO meeting_platform_sync_states (org_id, connection_id, enabled) VALUES (%s, %s, true) "
        "ON CONFLICT (org_id, connection_id) DO UPDATE SET enabled = true, checkpoint = NULL",
        (org_id, connection_id))


def member_connections(conn, org_id: str, user_id: str) -> list[dict]:
    """Presentation-safe: provider, account and sync status for one person in one organization. Never
    selects tokens or paging state."""
    return [dict(r) for r in conn.execute(
        "SELECT c.id, c.provider, c.provider_account_email, COALESCE(s.enabled, false) AS sync_enabled, "
        "s.last_synced_at FROM meeting_platform_connections c "
        "LEFT JOIN meeting_platform_sync_states s ON s.connection_id = c.id AND s.org_id = %s "
        "WHERE c.user_id = %s ORDER BY c.provider", (org_id, user_id)).fetchall()]


def org_connected_providers(conn, org_id: str) -> dict[str, set[str]]:
    """user id -> the meeting platforms they've connected for this organization (Teams included)."""
    out: dict[str, set[str]] = {}
    for r in conn.execute(
            "SELECT c.user_id, c.provider FROM meeting_platform_connections c "
            "JOIN meeting_platform_sync_states s ON s.connection_id = c.id AND s.org_id = %s AND s.enabled",
            (org_id,)).fetchall():
        out.setdefault(str(r["user_id"]), set()).add(r["provider"])
    for r in conn.execute(
            "SELECT c.user_id FROM user_calendar_connections c "
            "JOIN meeting_transcript_sync_states s ON s.connection_id = c.id AND s.org_id = %s AND s.enabled "
            "WHERE c.provider = 'microsoft' AND c.transcripts_enabled", (org_id,)).fetchall():
        out.setdefault(str(r["user_id"]), set()).add("teams")
    return out


def get_valid_access_token(conn, connection: dict, client) -> str:
    return personal_connections.valid_access_token(conn, _STORE, connection, client.refresh_access_token)


@dataclass(frozen=True)
class TranscriptSource:
    """One way finished transcripts arrive (an adapter for `pull`): Zoom, Webex and Google Meet through
    meeting_platform_connections, Teams through a Microsoft calendar connection (calendar_sync)."""
    state_table: str
    # Locks and returns this person's sync state for the organization, joined to their connection
    # (provider, provider_account_email), or nothing if it's off. Params: org_id, connection_id, user_id.
    state_query: str
    access_token: Callable  # (conn, user_id, connection_id, client) -> str
    read_batch: Callable    # (client, access_token, provider_checkpoint, now) -> TranscriptBatch
    source: Callable        # (state row) -> meeting_records.source


def pull(conn, source: TranscriptSource, org_id: str, user_id: str, connection_id: str, client, *,
         require_pending: bool = False, now: datetime | None = None) -> dict:
    """Read one bounded batch of this person's finished transcripts into meeting_records for this
    organization, staged once each as their personal source. The window is fixed when a scan starts;
    paging state is sealed to the organization, connection, person and account (paging_checkpoint)
    and committed with the staged meetings. last_synced_at moves only when a whole window finishes."""
    from pmo_agents.meeting_agent import tools as meeting_tools

    with conn.transaction():
        if not meeting_tools.is_meeting_analysis_enabled(conn, org_id):
            return {"pulled": 0, "skipped_duplicate": 0, "skipped": "meeting_analysis_disabled"}
        state = conn.execute(source.state_query, (org_id, connection_id, user_id)).fetchone()
        if state is None:
            return {"pulled": 0, "skipped_duplicate": 0, "skipped": "transcript_sync_not_enabled"}
        if require_pending and state["checkpoint"] is None:
            return {"pulled": 0, "skipped_duplicate": 0, "sync_complete": True}
        access_token = source.access_token(conn, user_id, connection_id, client)

        scope = paging_checkpoint.scope(org_id, connection_id, user_id, state["provider_account_email"])
        progress = paging_checkpoint.read(state["checkpoint"], scope)
        started_at = progress["started_at"] if progress else (now or datetime.now(timezone.utc))
        batch = source.read_batch(client, access_token, progress.get("provider") if progress else None, started_at)
        pulled = skipped = 0
        for t in batch.transcripts:
            staged = meeting_tools.stage_meeting(
                conn, org_id, source.source(state), t.title, t.text, external_id=t.external_id,
                occurred_at=t.occurred_at, attendees=t.attendees, owner_user_id=str(user_id), source_url=t.source_url)
            pulled, skipped = (pulled + 1, skipped) if staged else (pulled, skipped + 1)

        checkpoint = (paging_checkpoint.seal(scope, started_at, provider=batch.checkpoint)
                      if batch.checkpoint is not None else None)
        conn.execute(
            f"UPDATE {source.state_table} SET checkpoint = %s, "
            "last_synced_at = CASE WHEN %s::text IS NULL THEN %s ELSE last_synced_at END "
            "WHERE org_id = %s AND connection_id = %s",
            (checkpoint, checkpoint, started_at, org_id, connection_id))
        return {"pulled": pulled, "skipped_duplicate": skipped, "sync_complete": checkpoint is None}


def _platform_token(conn, user_id, connection_id, client):
    connection = fetch_connection(conn, user_id, connection_id)
    if connection is None:
        raise MeetingPlatformAuthError("This connection was removed. Connect it again.")
    return get_valid_access_token(conn, connection, client)


PLATFORMS = TranscriptSource(
    state_table="meeting_platform_sync_states",
    state_query="SELECT s.*, c.provider, c.provider_account_email FROM meeting_platform_sync_states s "
                "JOIN meeting_platform_connections c ON c.id = s.connection_id "
                "JOIN user_orgs uo ON uo.org_id = s.org_id AND uo.user_id = c.user_id "
                "WHERE s.org_id = %s AND s.connection_id = %s AND c.user_id = %s AND s.enabled FOR UPDATE OF s",
    access_token=_platform_token,
    read_batch=lambda client, token, checkpoint, now: client.list_transcripts_batch(token, checkpoint, now=now),
    source=lambda state: state["provider"],
)


def pull_transcripts(conn, org_id: str, user_id: str, connection_id: str, client, *,
                     require_pending: bool = False, now: datetime | None = None) -> dict:
    """Zoom, Webex or Google Meet: one bounded batch (see `pull`)."""
    return pull(conn, PLATFORMS, org_id, user_id, connection_id, client, require_pending=require_pending, now=now)

