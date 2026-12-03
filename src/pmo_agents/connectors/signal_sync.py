"""Atomic, bounded native signal imports with encrypted, connector-bound progress."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import uuid

from pmo_agents.connectors import tools
from pmo_agents.connectors.base import SignalBatch
from pmo_agents.connectors.errors import ConnectorError, ConnectorNotFoundError
from pmo_agents.connectors.native_signals import PERSONAL_SIGNAL_TYPES
from pmo_agents.connectors.read_http import ChangedSignalScan, ExpiredSignalAuth, ExpiredSignalCursor
from pmo_agents.connectors.registry import get_connector
from pmo_agents.connectors.salesforce_oauth import SalesforceOAuthClient
from pmo_agents.connectors import org_credentials
from pmo_agents.connectors.teams_oauth import TeamsOAuthClient, needs_refresh
from pmo_agents.connectors.teams_oauth import renew as teams_renew
from pmo_agents import paging_checkpoint


def _locked_native_connector(conn, org_id, connector_id, actor_user_id=None):
    """Authorize the current source under the same lock used by worker/manual imports."""
    raw = conn.execute('SELECT * FROM org_connectors WHERE org_id = %s AND id = %s FOR UPDATE',
                       (org_id, connector_id)).fetchone()
    if (raw is None or raw['connector_type'] not in PERSONAL_SIGNAL_TYPES
            or raw['category'] != 'signal' or raw['project_id'] is not None
            or (actor_user_id is not None and str(raw['config'].get('owner_user_id')) != str(actor_user_id))):
        raise ConnectorNotFoundError(connector_id)
    owner = str(uuid.UUID(str(raw['config'].get('owner_user_id'))))
    if not conn.execute('SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s FOR KEY SHARE',
                        (org_id, owner)).fetchone():
        raise ValueError('The connecting member must belong to this organization')
    # Credentials are decrypted only after membership and any user-facing ownership check.
    return tools.fetch_enabled_connector(conn, org_id, connector_id, expected_category='signal'), owner


def _scope(row):
    # Progress belongs to this connector/source selection, not to one short-lived bearer token.
    # OAuth refresh can rotate both access and refresh tokens during a scan; including credentials
    # here would make legitimate refresh look like a different source and discard resumable state.
    return sha256(json.dumps(dict(org=str(row['org_id']), connector=str(row['id']),
                                  type=row['connector_type'], config=row['config']),
                              sort_keys=True, default=str).encode()).hexdigest()


def _renew_salesforce(conn, org_id, row, oauth_client=None, *, rejected_token=None) -> dict:
    """Salesforce reports expiry only by rejecting a token, so it's renewed then, once, unless another
    import already renewed it (connectors.org_credentials). A renewal that names a different
    Salesforce org is refused: the source must be reconnected."""
    client = oauth_client or SalesforceOAuthClient()
    expected = str(row['config'].get('instance_url') or '').rstrip('/')

    def refresh(creds):
        if not creds.get('refresh_token') or not getattr(client, 'configured', True):
            raise ConnectorError('Salesforce authorization expired; reconnect this source') from None
        token_data = client.refresh_access_token(creds['refresh_token'])
        if not token_data.get('access_token'):
            raise ConnectorError('Salesforce token refresh returned no access token')
        instance_url = token_data.get('instance_url')
        if instance_url and instance_url.rstrip('/') != expected:
            raise ConnectorError('Salesforce token refresh returned a different org; reconnect this source')
        return {'access_token': token_data['access_token'],
                'refresh_token': token_data.get('refresh_token') or creds['refresh_token']}

    try:
        return org_credentials.renew(conn, org_id, str(row['id']), refresh,
                                     needed=lambda creds: creds.get('access_token') == rejected_token)
    except LookupError:
        raise ConnectorNotFoundError(str(row['id'])) from None


def _renewed_adapter(row, credentials):
    row['credentials'] = credentials
    return get_connector(row['connector_type'], row['config'], credentials)


def _signed_in_teams(row) -> bool:
    return row['connector_type'] == 'teams_signal' and bool((row['credentials'] or {}).get('refresh_token'))


def restart_native_import(conn, org_id, connector_id, *, actor_user_id):
    """Owner-authorized replay of a pending scan; never reads a provider or destroys evidence."""
    with conn.transaction():
        row, _owner = _locked_native_connector(conn, org_id, connector_id, actor_user_id)
        if row['signal_sync_checkpoint'] is None:
            return False  # restarting a completed/never-started source cannot schedule new work
        checkpoint = paging_checkpoint.seal(_scope(row), datetime.now(timezone.utc),
            since=row['last_synced_at'].isoformat() if row['last_synced_at'] else None,
            provider={}, recovery_count=0)
        conn.execute('UPDATE org_connectors SET signal_sync_checkpoint = %s WHERE org_id = %s AND id = %s',
                     (checkpoint, org_id, connector_id))
        tools.mark_connector_sync_pending(conn, connector_id)
        return True


def sync_native_signals(conn, org_id, connector_id, since=None, *, actor_user_id=None, require_pending=False,
                        salesforce_oauth_client=None, teams_oauth_client=None):
    # Renew a signed-in Teams source before the import, in its own transaction: Microsoft replaces
    # the refresh token on every renewal, and a failed import below must not roll the new one back.
    with conn.transaction():
        row, _owner = _locked_native_connector(conn, org_id, connector_id, actor_user_id)
        from pmo_agents import pilot_setup
        if (_signed_in_teams(row) and needs_refresh(row['credentials'])
                and pilot_setup.read_allowed(conn, org_id, row['connector_type'])):
            teams_renew(conn, org_id, connector_id, teams_oauth_client or TeamsOAuthClient())
    with conn.transaction():
        # Concurrent worker/manual runs must not fork the same provider scan. Re-fetch configuration
        # under this lock so a disconnect, disable or owner change cannot race its authorization.
        row, owner = _locked_native_connector(conn, org_id, connector_id, actor_user_id)
        from pmo_agents import pilot_setup
        if not pilot_setup.read_allowed(conn, org_id, row["connector_type"]):
            return {**pilot_setup.skipped_read(), "connector_id": connector_id}
        if require_pending and row['signal_sync_checkpoint'] is None:
            return dict(synced=True, connector_id=connector_id, messages_created=0,
                        messages_skipped_duplicate=0, sync_complete=True, cursor_restarted=False)
        scope = _scope(row)
        try:  # a checkpoint made for another source selection restarts the scan rather than failing
            progress = None if since is not None else paging_checkpoint.read(row['signal_sync_checkpoint'], scope)
        except paging_checkpoint.CheckpointMismatch:
            progress = None
        started_at = progress['started_at'] if progress else datetime.now(timezone.utc)
        effective_since = (datetime.fromisoformat(progress['since']) if progress['since'] else None) if progress else (
            since if since is not None else row['last_synced_at'])
        adapter = get_connector(row['connector_type'], row['config'], row['credentials'])
        reset = False
        recovery_count = progress.get('recovery_count', 0) if progress else 0
        try:
            batch = adapter.pull_comms_batch(effective_since, progress['provider'] if progress else None)
        except ExpiredSignalAuth:
            rejected = (row['credentials'] or {}).get('access_token')
            if row['connector_type'] == 'salesforce_signal':
                adapter = _renewed_adapter(row, _renew_salesforce(
                    conn, org_id, row, salesforce_oauth_client, rejected_token=rejected))
            elif _signed_in_teams(row):
                adapter = _renewed_adapter(row, teams_renew(
                    conn, org_id, connector_id, teams_oauth_client or TeamsOAuthClient(), rejected_token=rejected))
            else:
                raise
            # Retry this bounded provider page exactly once with the refreshed credential. A
            # second auth failure propagates; we never loop or advance the watermark on failure.
            batch = adapter.pull_comms_batch(effective_since, progress['provider'] if progress else None)
        except (ExpiredSignalCursor, ChangedSignalScan) as exc:
            if progress is None and not isinstance(exc, ChangedSignalScan):
                raise
            if recovery_count >= 1:
                raise ConnectorError('Source cursor recovery limit reached; restart the import') from None
            # Known locator expiration or a changed numbered scan replays from the same watermark.
            # Existing evidence IDs
            # deduplicate; arbitrary HTTP failures never discard progress or advance the watermark.
            # Save an empty provider checkpoint for the next bounded invocation to replay.
            # Retrying immediately could double this invocation's request budget.
            batch = SignalBatch([], {})
            reset = True
            recovery_count += 1
        created = duplicate = 0
        for message in batch.messages:
            mid = tools.insert_inbox_message_from_external(conn, org_id, connector_id, row['connector_type'],
                                                          message, owner_user_id=owner)
            if mid is None:
                duplicate += 1
            else:
                created += 1
        checkpoint = None
        if batch.checkpoint is not None:
            checkpoint = paging_checkpoint.seal(scope, started_at,
                since=effective_since.isoformat() if effective_since else None, provider=batch.checkpoint,
                recovery_count=recovery_count)
        conn.execute('UPDATE org_connectors SET signal_sync_checkpoint = %s, '
                     'last_synced_at = CASE WHEN %s THEN %s ELSE last_synced_at END WHERE org_id = %s AND id = %s',
                     (checkpoint, batch.checkpoint is None, started_at, org_id, connector_id))
        if batch.checkpoint is None:
            tools.clear_connector_sync_pending(conn, connector_id)
        else:
            # Continue through the existing bounded worker cadence, subject to its organization,
            # connector and entitlement gates. No arbitrary scheduler or model action is involved.
            tools.mark_connector_sync_pending(conn, connector_id)
        return dict(synced=True, connector_id=connector_id, messages_created=created,
                    messages_skipped_duplicate=duplicate, sync_complete=batch.checkpoint is None,
                    cursor_restarted=reset)
