from datetime import datetime, timezone
import json

import httpx
import pytest

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.native_signals import SalesforceSignalConnector, TeamsSignalConnector
from pmo_agents.connectors.registry import CONNECTOR_FACTORIES
from pmo_agents.connectors.sync import sync_signal_messages
from pmo_agents.connectors.signal_sync import restart_native_import, sync_native_signals
from pmo_agents.connectors.tools import create_org_connector
from pmo_agents.encryption import decrypt_text
from pmo_agents.source_access import can_read_messages

ORIGIN = 'https://example.my.salesforce.com'
PREFIX = '/services/data/v60.0/query'
SINCE = datetime(2026, 9, 30, tzinfo=timezone.utc)


def opportunity(page):
    return dict(Id=f'006{page:012d}', Name=f'Sale {page}', LastModifiedDate='2026-10-01T00:00:00Z')


def salesforce_transport(total, fault=None, requests=None):
    def handle(request):
        page = 0 if request.url.path == PREFIX else int(request.url.path.rsplit('-', 1)[1])
        if requests is not None:
            requests.append(page)
        if fault and fault(page):
            return httpx.Response(503, json={})
        return httpx.Response(200, json=dict(records=[opportunity(page)], done=page == total - 1,
            **({} if page == total - 1 else dict(nextRecordsUrl=f'{PREFIX}/opaque-{page + 1}'))))
    return httpx.MockTransport(handle)


def salesforce(transport):
    return SalesforceSignalConnector(dict(instance_url=ORIGIN, api_version='v60.0'),
                                     {'access_token': 'test'}, transport=transport)


def test_salesforce_resumes_beyond_old_page_cap_without_restarting():
    requests = []
    adapter = salesforce(salesforce_transport(105, requests=requests))
    checkpoint = None
    messages = []
    while True:
        batch = adapter.pull_comms_batch(SINCE, checkpoint, max_pages=3)
        messages.extend(batch.messages)
        checkpoint = batch.checkpoint
        if checkpoint is None:
            break
    assert requests == list(range(105))
    assert len({m.external_id for m in messages}) == 105


def test_teams_resumes_inside_reply_chain_and_then_next_root_page():
    base = 'https://graph.microsoft.com/v1.0/teams/team/channels/channel/messages'
    requests = []
    def message(mid, body='New reply', changed='2026-10-01T01:00:00Z'):
        return dict(id=mid, createdDateTime=changed, body={'contentType': 'text', 'content': body})
    def handle(request):
        path = request.url.path
        requests.append(str(request.url))
        if '/root/replies' in path:
            if request.url.params.get('page'):
                return httpx.Response(200, json={'value': [message('reply2')]})
            return httpx.Response(200, json={'value': [message('reply1')], '@odata.nextLink': base + '/root/replies?page=2'})
        if '/next/replies' in path:
            return httpx.Response(200, json={'value': [message('reply3')]})
        if request.url.params.get('page'):
            return httpx.Response(200, json={'value': [message('next', 'Next root')]})
        return httpx.Response(200, json={'value': [message('root', 'Old root', '2026-09-01T00:00:00Z')],
                                        '@odata.nextLink': base + '?page=2'})
    adapter = TeamsSignalConnector({'team_id': 'team', 'channel_id': 'channel'}, {'access_token': 'test'},
                                    transport=httpx.MockTransport(handle))
    checkpoint = None
    rows = []
    while True:
        batch = adapter.pull_comms_batch(SINCE, checkpoint, max_pages=1)
        rows.extend(batch.messages)
        checkpoint = batch.checkpoint
        if checkpoint is None:
            break
    assert len(requests) == 5
    assert [m.external_id.split('@')[0] for m in rows] == ['root/reply1', 'root/reply2', 'next/next', 'next/reply3']


def test_repeated_link_is_detected_across_batches():
    def handle(request):
        return httpx.Response(200, json={'records': [], 'done': False, 'nextRecordsUrl': PREFIX + '/repeat'})
    adapter = salesforce(httpx.MockTransport(handle))
    first = adapter.pull_comms_batch(None, max_pages=1)
    second = adapter.pull_comms_batch(None, first.checkpoint, max_pages=1)
    original = json.dumps(second.checkpoint, sort_keys=True)
    with pytest.raises(ConnectorError, match='repeated'):
        adapter.pull_comms_batch(None, second.checkpoint, max_pages=1)
    assert json.dumps(second.checkpoint, sort_keys=True) == original


def test_teams_overlapping_root_pages_do_not_repeat_completed_reply_reads():
    base = 'https://graph.microsoft.com/v1.0/teams/team/channels/channel/messages'
    requests = []
    def handle(request):
        requests.append(str(request.url))
        if request.url.path.endswith('/replies'):
            return httpx.Response(200, json={'value': []})
        rows = [{'id': 'one'}] if not request.url.params.get('page') else [{'id': 'one'}, {'id': 'two'}]
        return httpx.Response(200, json={'value': rows, **({} if request.url.params.get('page') else
                                            {'@odata.nextLink': base + '?page=2'})})
    adapter = TeamsSignalConnector({'team_id': 'team', 'channel_id': 'channel'}, {'access_token': 'test'},
                                    transport=httpx.MockTransport(handle))
    checkpoint = None
    while True:
        batch = adapter.pull_comms_batch(None, checkpoint, max_pages=1)
        checkpoint = batch.checkpoint
        if checkpoint is None:
            break
    assert len(requests) == 4 and sum('/one/replies' in url for url in requests) == 1


@pytest.mark.parametrize('url', ['https://evil.example/services/data/v60.0/query/token', ORIGIN + PREFIX + 'All'])
def test_resumed_cursor_is_guarded_before_forwarding_credentials(url):
    def never(request):
        pytest.fail('An unsafe checkpoint must not make a request')
    with pytest.raises(ConnectorError, match='unsafe'):
        salesforce(httpx.MockTransport(never)).pull_comms_batch(None, dict(url=url, initial=False, seen=[]))


def connector(conn, org, owner):
    return create_org_connector(conn, org, None, 'salesforce_signal', 'signal',
        config=dict(owner_user_id=owner, instance_url=ORIGIN, api_version='v60.0'), credentials={'access_token': 'test'})


def row(conn, cid):
    return conn.execute('SELECT * FROM org_connectors WHERE id = %s', (cid,)).fetchone()


@pytest.mark.parametrize('failure', ['http', 'write'])
def test_batch_evidence_and_encrypted_cursor_commit_together(pg_conn, org_id, member_id, monkeypatch, failure):
    from pmo_agents.connectors import tools
    fail = [False]
    requests = []
    transport = salesforce_transport(8, fault=lambda p: fail[0] and failure == 'http' and p == 6, requests=requests)
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'salesforce_signal', lambda config, credentials:
        SalesforceSignalConnector(config, credentials, transport=transport))
    cid = connector(pg_conn, org_id, member_id)
    first = sync_signal_messages(pg_conn, org_id, cid, SINCE)
    assert first['messages_created'] == 5 and not first['sync_complete']
    saved = row(pg_conn, cid)
    assert saved['last_synced_at'] is None and 'opaque' not in saved['signal_sync_checkpoint']
    progress = json.loads(decrypt_text(saved['signal_sync_checkpoint']))
    assert progress['provider']['url'].endswith('opaque-5')
    initial_watermark = datetime.fromisoformat(progress['started_at'])
    original_insert = tools.insert_inbox_message_from_external
    writes = [0]
    def insert(*args, **kwargs):
        writes[0] += 1
        if fail[0] and failure == 'write' and writes[0] == 2:
            raise RuntimeError('write failed')
        return original_insert(*args, **kwargs)
    monkeypatch.setattr(tools, 'insert_inbox_message_from_external', insert)
    fail[0] = True
    with pytest.raises((ConnectorError, RuntimeError)):
        sync_signal_messages(pg_conn, org_id, cid)
    assert row(pg_conn, cid)['signal_sync_checkpoint'] == saved['signal_sync_checkpoint']
    assert row(pg_conn, cid)['last_synced_at'] is None
    assert pg_conn.execute('SELECT 1 FROM pending_connector_syncs WHERE org_connector_id = %s', (cid,)).fetchone()
    assert pg_conn.execute('SELECT count(*) AS n FROM inbox_messages WHERE external_source = %s', (cid,)).fetchone()['n'] == 5
    fail[0] = False
    done = sync_signal_messages(pg_conn, org_id, cid)
    assert done['messages_created'] == 3 and done['sync_complete']
    assert row(pg_conn, cid)['last_synced_at'] == initial_watermark
    assert row(pg_conn, cid)['signal_sync_checkpoint'] is None
    assert not pg_conn.execute('SELECT 1 FROM pending_connector_syncs WHERE org_connector_id = %s', (cid,)).fetchone()
    messages = pg_conn.execute('SELECT id, owner_user_id FROM inbox_messages WHERE external_source = %s', (cid,)).fetchall()
    assert len(messages) == 8 and all(str(m['owner_user_id']) == member_id for m in messages)
    assert can_read_messages(pg_conn, org_id, member_id, [str(m['id']) for m in messages])
    assert not can_read_messages(pg_conn, org_id, 'another-person', [str(m['id']) for m in messages])
    assert requests.count(0) == 1


def test_worker_continues_partial_imports_and_rechecks_automation_gates(pg_conn, org_id, member_id, monkeypatch):
    from pmo_agents.entitlements import grant_entitlement
    from pmo_agents.worker.jobs import build_catalog, JobContext
    from pmo_agents.connectors.base import SignalBatch
    remaining = [3]
    class Fake:
        def __init__(self, config, credentials): pass
        def pull_comms_batch(self, since, checkpoint):
            remaining[0] -= 1
            return SignalBatch([], {'next': remaining[0]} if remaining[0] else None)
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'salesforce_signal', Fake)
    pg_conn.execute('UPDATE orgs SET automation_enabled = true WHERE id = %s', (org_id,))
    grant_entitlement(pg_conn, org_id, 'project_signals')
    cid = connector(pg_conn, org_id, member_id)
    job = next(j for j in build_catalog() if j.name == 'connector_sync_triggered')
    assert job.list_scopes(pg_conn) == []
    assert not sync_signal_messages(pg_conn, org_id, cid)['sync_complete']
    scopes = job.list_scopes(pg_conn)
    assert [s.key for s in scopes] == [cid]
    pg_conn.execute('UPDATE orgs SET automation_enabled = false WHERE id = %s', (org_id,))
    assert job.list_scopes(pg_conn) == []
    pg_conn.execute('UPDATE orgs SET automation_enabled = true WHERE id = %s', (org_id,))
    pg_conn.execute('UPDATE org_connectors SET enabled = false WHERE id = %s', (cid,))
    assert job.list_scopes(pg_conn) == []
    pg_conn.execute('UPDATE org_connectors SET enabled = true WHERE id = %s', (cid,))
    result = job.run(pg_conn, scopes[0], JobContext())
    assert not result['sync_complete'] and remaining[0] == 1
    assert [s.key for s in job.list_scopes(pg_conn)] == [cid]
    assert job.run(pg_conn, scopes[0], JobContext())['sync_complete'] and remaining[0] == 0
    assert job.list_scopes(pg_conn) == []


def test_configuration_change_discards_progress_before_reading_another_channel(pg_conn, org_id, member_id, monkeypatch):
    from pmo_agents.connectors.base import SignalBatch
    from psycopg.types.json import Jsonb
    calls = []
    class Fake:
        def __init__(self, config, credentials):
            self.config = config
        def pull_comms_batch(self, since, checkpoint):
            calls.append((self.config['channel_id'], checkpoint))
            return SignalBatch([], {'opaque': 'old-channel-page'})
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'teams_signal', Fake)
    cid = create_org_connector(pg_conn, org_id, None, 'teams_signal', 'signal',
        config=dict(owner_user_id=member_id, team_id='team', channel_id='one'))
    sync_signal_messages(pg_conn, org_id, cid)
    sync_signal_messages(pg_conn, org_id, cid)
    pg_conn.execute('UPDATE org_connectors SET config = %s WHERE id = %s',
                    (Jsonb(dict(owner_user_id=member_id, team_id='team', channel_id='two')), cid))
    sync_signal_messages(pg_conn, org_id, cid)
    assert calls == [('one', None), ('one', {'opaque': 'old-channel-page'}), ('two', None)]


def test_expired_salesforce_locator_replays_safely_from_same_watermark(pg_conn, org_id, member_id, monkeypatch):
    expired = [False]
    base_transport = salesforce_transport(8)
    def handle(request):
        if expired[0] and request.url.path.endswith('opaque-5'):
            expired[0] = False
            return httpx.Response(400, json=[{'errorCode': 'INVALID_QUERY_LOCATOR'}])
        return base_transport.handle_request(request)
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'salesforce_signal', lambda config, credentials:
        SalesforceSignalConnector(config, credentials, transport=httpx.MockTransport(handle)))
    cid = connector(pg_conn, org_id, member_id)
    sync_signal_messages(pg_conn, org_id, cid, SINCE)
    started = json.loads(decrypt_text(row(pg_conn, cid)['signal_sync_checkpoint']))['started_at']
    expired[0] = True
    replay = sync_signal_messages(pg_conn, org_id, cid)
    assert replay['cursor_restarted'] and replay['messages_skipped_duplicate'] == 0
    assert replay['messages_created'] == 0 and not replay['sync_complete']
    assert json.loads(decrypt_text(row(pg_conn, cid)['signal_sync_checkpoint']))['started_at'] == started
    replayed = sync_signal_messages(pg_conn, org_id, cid)
    assert not replayed['sync_complete'] and replayed['messages_skipped_duplicate'] == 5
    assert sync_signal_messages(pg_conn, org_id, cid)['sync_complete']
    assert pg_conn.execute('SELECT count(*) AS n FROM inbox_messages WHERE external_source = %s', (cid,)).fetchone()['n'] == 8


def test_sources_exposes_only_own_progress_without_provider_checkpoint(pg_conn, org_id, member_id, monkeypatch):
    from pmo_agents.connectors.base import SignalBatch
    from webapp.today_context import sources_context as _sources_context
    class Fake:
        def __init__(self, config, credentials): pass
        def pull_comms_batch(self, since, checkpoint):
            return SignalBatch([], {'page': 'sensitive-provider-token'})
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'salesforce_signal', Fake)
    cid = connector(pg_conn, org_id, member_id)
    sync_signal_messages(pg_conn, org_id, cid)
    visible = _sources_context(pg_conn, org_id, {'id': member_id})['signal_connectors']
    assert len(visible) == 1 and visible[0]['import_in_progress']
    assert 'sensitive-provider-token' not in str(visible) and 'signal_sync_checkpoint' not in visible[0]
    other = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('source-reader@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)', (other, org_id))
    assert _sources_context(pg_conn, org_id, {'id': other})['signal_connectors'] == []


def test_repeated_locator_expiration_is_bounded_until_owner_restarts(pg_conn, org_id, member_id, monkeypatch):
    expired = [False]
    requests = []
    base_transport = salesforce_transport(8, requests=requests)
    def handle(request):
        if expired[0] and request.url.path.endswith('opaque-5'):
            requests.append('expired')
            return httpx.Response(400, json=[{'errorCode': 'INVALID_QUERY_LOCATOR'}])
        return base_transport.handle_request(request)
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'salesforce_signal', lambda config, credentials:
        SalesforceSignalConnector(config, credentials, transport=httpx.MockTransport(handle)))
    cid = connector(pg_conn, org_id, member_id)
    pg_conn.execute('UPDATE org_connectors SET last_synced_at = %s WHERE id = %s', (SINCE, cid))
    assert not sync_signal_messages(pg_conn, org_id, cid)['sync_complete']
    first = row(pg_conn, cid)
    original = json.loads(decrypt_text(first['signal_sync_checkpoint']))
    expired[0] = True
    before = len(requests)
    assert sync_signal_messages(pg_conn, org_id, cid)['cursor_restarted']
    assert len(requests) == before + 1  # failed request does not launch another five-page batch
    replay = sync_signal_messages(pg_conn, org_id, cid)
    assert replay['messages_skipped_duplicate'] == 5 and not replay['sync_complete']
    saved = row(pg_conn, cid)
    progress = json.loads(decrypt_text(saved['signal_sync_checkpoint']))
    assert progress['recovery_count'] == 1 and progress['started_at'] == original['started_at']
    before = len(requests)
    with pytest.raises(ConnectorError, match='recovery limit'):
        sync_signal_messages(pg_conn, org_id, cid)
    assert len(requests) == before + 1 and row(pg_conn, cid) == saved
    assert saved['last_synced_at'] == SINCE
    assert pg_conn.execute('SELECT 1 FROM pending_connector_syncs WHERE org_connector_id = %s', (cid,)).fetchone()
    before = len(requests)
    assert restart_native_import(pg_conn, org_id, cid, actor_user_id=member_id)
    assert len(requests) == before
    restart = row(pg_conn, cid)
    progress = json.loads(decrypt_text(restart['signal_sync_checkpoint']))
    assert progress['provider'] == {} and progress['recovery_count'] == 0
    assert progress['since'] == SINCE.isoformat() and restart['last_synced_at'] == SINCE
    assert restart['credentials'] == saved['credentials'] and restart['enabled'] == saved['enabled']
    expired[0] = False
    assert sync_native_signals(pg_conn, org_id, cid, actor_user_id=member_id, require_pending=True)['messages_skipped_duplicate'] == 5
    assert sync_native_signals(pg_conn, org_id, cid, actor_user_id=member_id, require_pending=True)['sync_complete']
    assert row(pg_conn, cid)['last_synced_at'] == datetime.fromisoformat(progress['started_at'])
    assert pg_conn.execute('SELECT count(*) AS n FROM inbox_messages WHERE external_source = %s', (cid,)).fetchone()['n'] == 8


@pytest.mark.parametrize('provider', ['teams_signal', 'salesforce_signal'])
def test_explicit_native_restart_recovers_invalid_progress_atomically_and_only_when_pending(
    pg_conn, org_id, member_id, monkeypatch, provider,
):
    from pmo_agents.connectors import tools
    config = dict(owner_user_id=member_id, team_id='team', channel_id='channel', instance_url=ORIGIN, api_version='v60.0')
    cid = create_org_connector(pg_conn, org_id, None, provider, 'signal', config=config, credentials={'access_token': 'secret'})
    assert not restart_native_import(pg_conn, org_id, cid, actor_user_id=member_id)
    assert sync_native_signals(pg_conn, org_id, cid, actor_user_id=member_id, require_pending=True)['sync_complete']
    assert row(pg_conn, cid)['last_synced_at'] is None
    assert not pg_conn.execute('SELECT 1 FROM pending_connector_syncs WHERE org_connector_id = %s', (cid,)).fetchone()
    pg_conn.execute("UPDATE org_connectors SET signal_sync_checkpoint = 'invalid', last_synced_at = %s WHERE id = %s", (SINCE, cid))
    original = row(pg_conn, cid)
    mark = tools.mark_connector_sync_pending
    def broken(*args):
        mark(*args)
        raise RuntimeError('queue write failed')
    monkeypatch.setattr(tools, 'mark_connector_sync_pending', broken)
    with pytest.raises(RuntimeError, match='queue write'):
        restart_native_import(pg_conn, org_id, cid, actor_user_id=member_id)
    assert row(pg_conn, cid) == original
    assert not pg_conn.execute('SELECT 1 FROM pending_connector_syncs WHERE org_connector_id = %s', (cid,)).fetchone()
    monkeypatch.setattr(tools, 'mark_connector_sync_pending', mark)
    assert restart_native_import(pg_conn, org_id, cid, actor_user_id=member_id)
    assert json.loads(decrypt_text(row(pg_conn, cid)['signal_sync_checkpoint']))['since'] == SINCE.isoformat()
    assert row(pg_conn, cid)['last_synced_at'] == SINCE


@pytest.mark.parametrize('gate', ['nonowner', 'foreign_org', 'departed', 'disabled', 'shared'])
def test_native_recovery_checks_current_source_authorization_before_provider_reads(
    pg_conn, org_id, member_id, monkeypatch, gate,
):
    from psycopg.types.json import Jsonb
    from pmo_agents.connectors import signal_sync
    monkeypatch.setattr(signal_sync, 'get_connector', lambda *args: pytest.fail('unauthorized provider access'))
    cid = connector(pg_conn, org_id, member_id)
    pg_conn.execute("UPDATE org_connectors SET signal_sync_checkpoint = 'invalid' WHERE id = %s", (cid,))
    actor, org = member_id, org_id
    if gate == 'nonowner':
        actor = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('owner@example.com', 'x') RETURNING id").fetchone()['id'])
        pg_conn.execute('INSERT INTO user_orgs (org_id, user_id, is_owner) VALUES (%s, %s, true)', (org_id, actor))
    elif gate == 'foreign_org':
        org = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
        pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org, actor))
    elif gate == 'departed':
        pg_conn.execute('DELETE FROM user_orgs WHERE org_id = %s AND user_id = %s', (org_id, member_id))
    elif gate == 'disabled':
        pg_conn.execute('UPDATE org_connectors SET enabled = false WHERE id = %s', (cid,))
    elif gate == 'shared':
        pg_conn.execute("UPDATE org_connectors SET connector_type = 'slack_signal', config = %s WHERE id = %s", (Jsonb({}), cid))
    saved = row(pg_conn, cid)
    for action in ('restart', 'continue'):
        with pytest.raises((ValueError, ConnectorError)):
            if action == 'restart':
                restart_native_import(pg_conn, org, cid, actor_user_id=actor)
            else:
                sync_native_signals(pg_conn, org, cid, actor_user_id=actor, require_pending=True)
    assert row(pg_conn, cid) == saved
