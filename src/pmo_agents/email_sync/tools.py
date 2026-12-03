"""Connection CRUD, token-refresh logic, and the three on-demand entry points (pull recent email
in as candidate project signals, send a plain email directly as the connected user, and send an
already-approved Comms draft via that same connected account). No HTTP calls of its own -- those
live in the client modules (gmail_client.py/outlook_client.py); this module is pure DB +
orchestration logic, fully testable against FakeEmailClient. Mirrors calendar_sync/tools.py's
exact shape throughout.

Deliberately a THIRD, parallel path -- not a modification of either pre-existing "email" system:
notifications/email.py::SmtpEmailSender (org-wide broadcast, no per-user identity concept) is
untouched, and connectors/delivery.py::send_comms_draft + registry.py + slack_adapter.py (org-level
bot-token comms delivery) are untouched too. send_draft_via_email below reuses
connectors.tools.fetch_draft_for_send/insert_delivery_record and connectors.errors.
DraftNotApprovedError directly rather than duplicating any of that logic.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from urllib.parse import quote

from cryptography.fernet import InvalidToken

from pmo_agents.connectors.base import ExternalComm
from pmo_agents.connectors.errors import ConnectorError, DraftNotApprovedError
from pmo_agents.connectors.tools import (
    fetch_draft_for_send,
    insert_delivery_record,
    insert_inbox_message_from_external,
)
from pmo_agents.email_sync.base import EmailBatch, EmailClient
from pmo_agents.email_sync.errors import EmailAuthError, ExpiredEmailCursor
from pmo_agents import paging_checkpoint, personal_connections
from pmo_agents.encryption import decrypt_text

_EXPIRY_BUFFER = timedelta(seconds=60)
# Mail a new connection skips until its owner chooses otherwise (Your accounts -> What Ondatrace reads):
# Gmail's own Promotions, Social and Forums tabs, which are rarely about a project and would each cost an
# AI call in the signal scan. Outlook starts reading everything; its "Other" tab is offered, not assumed.
DEFAULT_SKIP_LABELS = {
    "google": [{"id": "CATEGORY_PROMOTIONS", "name": "Promotions"}, {"id": "CATEGORY_SOCIAL", "name": "Social"},
               {"id": "CATEGORY_FORUMS", "name": "Forums"}],
}


def _expires_at_from(token_data: dict) -> datetime | None:
    expires_in = token_data.get("expires_in")
    if expires_in is None:
        return None
    return datetime.now(timezone.utc) + timedelta(seconds=int(expires_in))


def _decrypt_token(value: str | None) -> str | None:
    """Own copy per this codebase's per-module norm -- mirrors calendar_sync.tools's identical
    helper. Falls back to the raw value on InvalidToken (a legacy row stored before encryption
    existed), but a genuinely missing ENCRYPTION_KEY still raises loudly via decrypt_text itself."""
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


def _reset_email_progress(conn, connection_id: str) -> None:
    """Another account's mail: scan progress and dedup identity belong to the old account."""
    conn.execute("UPDATE user_email_connections SET signal_account_generation = gen_random_uuid(), "
                 "last_synced_at = NULL WHERE id = %s", (connection_id,))


def _store(provider: str) -> personal_connections.Store:
    return personal_connections.Store("user_email_connections", EmailAuthError, _reset_email_progress,
                                      {"skip_labels": DEFAULT_SKIP_LABELS.get(provider, [])})


def create_connection(conn, user_id: str, provider: str, token_data: dict, account_email: str | None) -> str:
    """Reconnect a provider; account changes invalidate scan progress and dedup identity."""
    return personal_connections.save(conn, _store(provider), user_id, provider, token_data, account_email)


def read_choices(conn, user_id: str, provider: str) -> dict | None:
    """The mail this person's connection skips, and whether they've chosen it themselves."""
    row = conn.execute(
        "SELECT id, skip_labels, read_choices_confirmed_at FROM user_email_connections WHERE user_id = %s AND provider = %s",
        (user_id, provider),
    ).fetchone()
    if row is None:
        return None
    return {"connection_id": str(row["id"]), "skip": list(row["skip_labels"] or []),
            "confirmed": row["read_choices_confirmed_at"] is not None}


def save_read_choices(conn, user_id: str, provider: str, skip: list[dict]) -> bool:
    """Applies to mail pulled from now on; what was already pulled stays as evidence."""
    result = conn.execute(
        "UPDATE user_email_connections SET skip_labels = %s::jsonb, read_choices_confirmed_at = now() "
        "WHERE user_id = %s AND provider = %s",
        (json.dumps([{"id": str(e["id"]), "name": str(e["name"])} for e in skip]), user_id, provider),
    )
    return result.rowcount > 0


def fetch_connections_for_user(conn, user_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM user_email_connections WHERE user_id = %s ORDER BY provider", (user_id,)
    ).fetchall()
    return [_decrypt_connection_row(dict(r)) for r in rows]


def fetch_connection(conn, user_id: str, connection_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM user_email_connections WHERE id = %s AND user_id = %s",
        (connection_id, user_id),
    ).fetchone()
    return _decrypt_connection_row(dict(row)) if row is not None else None


def delete_connection(conn, user_id: str, connection_id: str) -> bool:
    result = conn.execute(
        "DELETE FROM user_email_connections WHERE id = %s AND user_id = %s",
        (connection_id, user_id),
    )
    return result.rowcount > 0


def get_valid_access_token(conn, connection: dict, email_client: EmailClient) -> str:
    return personal_connections.valid_access_token(conn, _store(connection.get("provider", "")), connection,
                                                   email_client.refresh_access_token)


def pull_emails_as_signal(conn, org_id: str, user_id: str, connection_id: str, email_client: EmailClient,
                          *, require_pending: bool = False) -> dict:
    """One atomic evidence batch. Never advance another organization's completed watermark."""
    with conn.transaction():
        row = conn.execute('SELECT * FROM user_email_connections WHERE id = %s AND user_id = %s FOR UPDATE',
                           (connection_id, user_id)).fetchone()
        if row is None:
            raise ValueError('no such email connection for this user')
        if not conn.execute('SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s FOR KEY SHARE',
                            (org_id, user_id)).fetchone():
            raise ValueError('The connecting member must belong to this organization')
        from pmo_agents import pilot_setup
        if not pilot_setup.read_allowed(conn, org_id, pilot_setup.personal_type(row['provider'], 'email')):
            return pilot_setup.skipped_read()
        connection = _decrypt_connection_row(dict(row))
        state = conn.execute('SELECT * FROM email_signal_sync_states WHERE org_id = %s AND connection_id = %s',
                             (org_id, connection_id)).fetchone()
        generation = connection['signal_account_generation']
        if state and state['account_generation'] != generation:
            state = None  # Reconnected to another account: neither cursor nor dedup identity carries over.
        if require_pending and (not state or state['checkpoint'] is None):
            return dict(pulled=0, skipped_duplicate=0, sync_complete=True)
        access_token = get_valid_access_token(conn, connection, email_client)
        scope = paging_checkpoint.scope(org_id, connection_id, user_id, generation)
        progress = paging_checkpoint.read(state['checkpoint'] if state else None, scope)
        completed = paging_checkpoint.read(state['completed_provider_state'] if state else None, scope)
        completed_provider = completed['provider'] if completed else None
        started_at = progress['started_at'] if progress else datetime.now(timezone.utc)
        since = (datetime.fromisoformat(progress['since']) if progress['since'] else None) if progress else (
            state['last_synced_at'] - timedelta(minutes=5) if state and state['last_synced_at'] else None)
        read_batch = getattr(email_client, 'list_messages_batch', None)
        read_changes = getattr(email_client, 'list_changes_batch', None)
        recovery_count = progress.get('recovery_count', 0) if progress else 0
        cursor_restarted = False
        try:
            if read_changes:
                batch = read_changes(access_token, since, progress['provider'] if progress else None,
                                     completed_provider)
            else:
                batch = (read_batch(access_token, since, progress['provider'] if progress else None) if read_batch else
                         EmailBatch(email_client.list_recent_messages(access_token, since)))
        except ExpiredEmailCursor:
            if not read_changes or (progress is None and completed_provider is None):
                raise
            if recovery_count >= 1:
                raise ConnectorError('Email cursor recovery limit reached; restart the import') from None
            # No second provider call in this invocation. Replay next time with the same scan
            # start and completed watermark; partially read evidence is retried/deduplicated.
            batch = EmailBatch([], dict(kind='bootstrap'))
            recovery_count += 1
            cursor_restarted = True
        pulled = skipped_duplicate = skipped_by_choice = 0
        skip = {str(e.get("id")) for e in connection.get("skip_labels") or [] if isinstance(e, dict)}
        source = str(connection_id) if generation is None else f'{connection_id}:{generation}'
        for message in batch.messages:
            if skip.intersection(message.labels):
                skipped_by_choice += 1  # The person chose not to have this kind of mail read.
                continue
            source_url = message.source_url
            if not source_url and connection['provider'] == 'google' and connection.get('provider_account_email'):
                # Gmail's API does not return a native webLink like Graph. authuser selects the
                # connected account explicitly when the browser has multiple Google sessions.
                source_url = (
                    "https://mail.google.com/mail/u/?authuser="
                    + quote(connection['provider_account_email'], safe='')
                    + "#all/" + quote(message.external_id, safe='')
                )
            external_comm = ExternalComm(external_id=message.external_id, author=message.sender,
                participants=tuple(message.recipients),
                body=f'{message.subject}\n\n{message.body}', occurred_at=message.occurred_at, source_url=source_url)
            message_id = insert_inbox_message_from_external(conn, org_id, source,
                f"{connection['provider']}_email", external_comm, owner_user_id=str(user_id))
            if message_id is None:
                skipped_duplicate += 1
            else:
                pulled += 1
        checkpoint = None
        if batch.checkpoint is not None:
            checkpoint = paging_checkpoint.seal(scope, started_at, since=since.isoformat() if since else None,
                                                provider=batch.checkpoint, recovery_count=recovery_count)
        completed_at = started_at if checkpoint is None else (state['last_synced_at'] if state else None)
        completed_cipher = state['completed_provider_state'] if state else None
        if checkpoint is None:
            completed_cipher = (paging_checkpoint.seal(scope, started_at, provider=batch.completed_state)
                                if batch.completed_state is not None else None)
        conn.execute('INSERT INTO email_signal_sync_states '
                     '(org_id, connection_id, account_generation, checkpoint, last_synced_at, completed_provider_state) '
                     'VALUES (%s, %s, %s, %s, %s, %s) '
                     'ON CONFLICT (org_id, connection_id) DO UPDATE SET account_generation = EXCLUDED.account_generation, '
                     'checkpoint = EXCLUDED.checkpoint, last_synced_at = EXCLUDED.last_synced_at, '
                     'completed_provider_state = EXCLUDED.completed_provider_state',
                     (org_id, connection_id, generation, checkpoint, completed_at, completed_cipher))
        if checkpoint is None:
            # Retained for account settings compatibility; never used as an ingestion cursor.
            conn.execute('UPDATE user_email_connections SET last_synced_at = %s WHERE id = %s', (started_at, connection_id))
        result = dict(pulled=pulled, skipped_duplicate=skipped_duplicate)
        if skipped_by_choice:
            result['skipped_by_choice'] = skipped_by_choice
        if read_batch or read_changes:
            result['sync_complete'] = checkpoint is None
        if cursor_restarted:
            result['cursor_restarted'] = True
        return result


def fetch_signal_connections_for_user(conn, org_id, user_id):
    """Presentation-safe metadata: no credentials or provider cursor enters Sources context."""
    return conn.execute('SELECT c.id, c.provider, c.provider_account_email, '
        'CASE WHEN s.account_generation IS NOT DISTINCT FROM c.signal_account_generation THEN s.last_synced_at END AS last_synced_at, '
        '(s.checkpoint IS NOT NULL AND s.account_generation IS NOT DISTINCT FROM c.signal_account_generation) '
        'AS import_in_progress FROM user_email_connections c '
        'LEFT JOIN email_signal_sync_states s ON s.connection_id = c.id AND s.org_id = %s '
        'WHERE c.user_id = %s AND EXISTS (SELECT 1 FROM user_orgs uo WHERE uo.org_id = %s AND uo.user_id = c.user_id) '
        'ORDER BY c.provider', (org_id, user_id, org_id)).fetchall()


def restart_signal_import(conn, org_id, user_id, connection_id):
    """Explicit recovery for a stalled scan. Retain evidence and the completed watermark."""
    with conn.transaction():
        row = conn.execute('SELECT signal_account_generation FROM user_email_connections '
                           'WHERE id = %s AND user_id = %s FOR UPDATE', (connection_id, user_id)).fetchone()
        if row is None:
            raise ValueError('no such email connection for this user')
        if not conn.execute('SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s FOR KEY SHARE',
                            (org_id, user_id)).fetchone():
            raise ValueError('The connecting member must belong to this organization')
        state = conn.execute('SELECT * FROM email_signal_sync_states WHERE org_id = %s AND connection_id = %s',
                             (org_id, connection_id)).fetchone()
        generation = row['signal_account_generation']
        if not state or state['checkpoint'] is None or state['account_generation'] != generation:
            return False
        since = state['last_synced_at'] - timedelta(minutes=5) if state['last_synced_at'] else None
        checkpoint = paging_checkpoint.seal(paging_checkpoint.scope(org_id, connection_id, user_id, generation),
                                            datetime.now(timezone.utc), since=since.isoformat() if since else None,
                                            provider=None)
        conn.execute('UPDATE email_signal_sync_states SET checkpoint = %s, completed_provider_state = NULL '
                     'WHERE org_id = %s AND connection_id = %s',
                     (checkpoint, org_id, connection_id))
        return True


def send_email(
    conn, user_id: str, connection_id: str, email_client: EmailClient, to_address: str, subject: str, body: str,
) -> dict:
    """The standalone "directly" send capability. Fails closed -- catches the real send failure
    into a returned dict, never raises past this function, mirroring
    push_project_milestones'/submit_order_to_pod's own fail-closed instinct."""
    connection = fetch_connection(conn, user_id, connection_id)
    if connection is None:
        return {"sent": False, "external_message_id": None, "error": "no such email connection for this user"}

    try:
        access_token = get_valid_access_token(conn, connection, email_client)
        external_message_id = email_client.send_message(access_token, to_address, subject, body)
    except Exception as exc:  # noqa: BLE001
        return {"sent": False, "external_message_id": None, "error": str(exc)}

    return {"sent": True, "external_message_id": external_message_id, "error": None}


def send_draft_via_email(
    conn, org_id: str, draft_id: str, user_id: str, connection_id: str, email_client: EmailClient, to_address: str,
) -> dict:
    """The Comms-draft delivery integration -- a NEW, parallel path alongside (never replacing)
    Slack's own send_comms_draft. Reuses connectors.tools.fetch_draft_for_send + connectors.errors.
    DraftNotApprovedError directly (identical approval check send_comms_draft already performs).
    Subject is derived deterministically from the draft's own audience, never invented content.
    Writes a comms_deliveries row via the EXISTING connectors.tools.insert_delivery_record with
    org_connector_id=None (already a valid, nullable FK) since this send never goes through
    org_connectors at all."""
    draft = fetch_draft_for_send(conn, draft_id)
    if draft is None:
        raise ValueError(f"no comms_drafts row found with id {draft_id!r}")
    if draft["approval_status"] != "approved":
        raise DraftNotApprovedError(draft_id, draft["approval_status"])

    connection = fetch_connection(conn, user_id, connection_id)
    if connection is None:
        raise ValueError("no such email connection for this user")

    subject = f"pmo-agents update -- {draft['audience'].replace('_', ' ')}"
    connector_type = f"{connection['provider']}_email"

    result = send_email(conn, user_id, connection_id, email_client, to_address, subject, draft["draft_text"])

    if result["sent"]:
        delivery_id = insert_delivery_record(
            conn, draft_id, None, connector_type, to_address, "sent",
            external_message_id=result["external_message_id"],
        )
        return {"sent": True, "delivery_id": delivery_id, "external_message_id": result["external_message_id"], "error": None}

    delivery_id = insert_delivery_record(
        conn, draft_id, None, connector_type, to_address, "failed", error_detail=result["error"],
    )
    return {"sent": False, "delivery_id": delivery_id, "external_message_id": None, "error": result["error"]}
