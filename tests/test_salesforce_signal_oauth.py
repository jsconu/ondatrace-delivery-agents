from datetime import datetime, timezone

from pmo_agents.connectors.base import ExternalComm, SignalBatch
from pmo_agents.connectors.read_http import ExpiredSignalAuth
from pmo_agents.connectors.registry import CONNECTOR_FACTORIES
from pmo_agents.connectors.signal_sync import sync_native_signals
from pmo_agents.connectors.tools import create_org_connector, fetch_enabled_connector
from pmo_agents.encryption import decrypt_text


def test_salesforce_expired_oauth_refreshes_once_and_preserves_partial_scan(pg_conn, org_id, member_id, monkeypatch):
    calls = []
    class Adapter:
        def __init__(self, config, credentials):
            self.credentials = credentials
        def pull_comms_batch(self, since, checkpoint):
            calls.append((self.credentials['access_token'], checkpoint))
            if self.credentials['access_token'] == 'expired':
                raise ExpiredSignalAuth('expired')
            if checkpoint is None:
                return SignalBatch(
                    [ExternalComm('one', None, 'First opportunity', datetime(2026, 10, 1, tzinfo=timezone.utc))],
                    {'cursor': 'page-2'},
                )
            return SignalBatch(
                [ExternalComm('two', None, 'Second opportunity', datetime(2026, 10, 1, tzinfo=timezone.utc))]
            )

    class OAuth:
        configured = True
        def refresh_access_token(self, refresh_token):
            assert refresh_token == 'refresh-1'
            return {
                'access_token': 'fresh',
                'refresh_token': 'refresh-2',
                'instance_url': 'https://example.my.salesforce.com',
            }

    monkeypatch.setitem(CONNECTOR_FACTORIES, 'salesforce_signal', Adapter)
    cid = create_org_connector(
        pg_conn, org_id, None, 'salesforce_signal', 'signal',
        config={
            'owner_user_id': member_id,
            'instance_url': 'https://example.my.salesforce.com',
            'api_version': 'v60.0',
            'auth_mode': 'oauth',
        },
        credentials={'access_token': 'expired', 'refresh_token': 'refresh-1'},
    )

    first = sync_native_signals(
        pg_conn, org_id, cid, actor_user_id=member_id, salesforce_oauth_client=OAuth(),
    )
    assert first['messages_created'] == 1 and not first['sync_complete']
    stored = fetch_enabled_connector(pg_conn, org_id, cid, 'signal')
    assert stored['credentials']['access_token'] == 'fresh'
    assert stored['credentials']['refresh_token'] == 'refresh-2'
    raw = pg_conn.execute('SELECT credentials, signal_sync_checkpoint FROM org_connectors WHERE id = %s', (cid,)).fetchone()
    assert 'fresh' not in str(raw['credentials']) and 'refresh-2' not in str(raw['credentials'])
    assert raw['signal_sync_checkpoint'] is not None

    second = sync_native_signals(pg_conn, org_id, cid, actor_user_id=member_id, salesforce_oauth_client=OAuth())
    assert second['messages_created'] == 1 and second['sync_complete']
    assert calls == [('expired', None), ('fresh', None), ('fresh', {'cursor': 'page-2'})]
    assert pg_conn.execute(
        'SELECT count(*) AS n FROM inbox_messages WHERE external_source = %s', (cid,)
    ).fetchone()['n'] == 2
