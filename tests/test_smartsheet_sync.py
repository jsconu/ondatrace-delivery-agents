"""Numbered pages must never complete a mixed-version sheet import."""
from copy import deepcopy
from datetime import datetime, timezone
import json

import httpx
import pytest

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.native_signals import SmartsheetSignalConnector
from pmo_agents.connectors.read_http import ChangedSignalScan
from pmo_agents.connectors.registry import CONNECTOR_FACTORIES
from pmo_agents.connectors.signal_sync import restart_native_import, sync_native_signals
from pmo_agents.connectors.tools import create_org_connector
from pmo_agents.encryption import decrypt_text
from pmo_agents.source_access import can_read_messages


SINCE = datetime(2026, 9, 30, tzinfo=timezone.utc)


def sheet(page, *, version=7, total=601):
    return dict(id=123, version=version, name='Launch', columns=[dict(id=1, title='Task')],
        rows=[dict(id=i, modifiedAt='2026-10-01T00:00:00Z',
                   permaLink=f'https://app.smartsheet.com/sheets/abc?rowId={i}',
                   cells=[dict(columnId=1, value=f'Work {i}')])
              for i in range((page - 1) * 100 + 1, min(page * 100, total) + 1)])


def adapter(handle):
    return SmartsheetSignalConnector({'sheet_id': 123}, {'access_token': 'test'},
                                     transport=httpx.MockTransport(handle))


def test_stable_sheet_resumes_bounded_pages_without_losing_rows():
    requests = []
    def handle(request):
        page = int(request.url.params['page'])
        requests.append(page)
        assert request.method == 'GET' and request.url.host == 'api.smartsheet.com'
        assert request.url.params['rowsModifiedSince'] == '2026-09-29T23:55:00+00:00'
        return httpx.Response(200, json=sheet(page))
    source = adapter(handle)
    first = source.pull_comms_batch(SINCE)
    assert requests == [1, 2, 3, 4, 5] and len(first.messages) == 500
    saved = deepcopy(first.checkpoint)
    assert saved['sheet_version'] == 7 and saved['page'] == 6
    last = source.pull_comms_batch(SINCE, first.checkpoint)
    assert first.checkpoint == saved and last.checkpoint is None
    assert requests == [1, 2, 3, 4, 5, 6, 7]
    assert len({m.external_id for m in first.messages + last.messages}) == 601


@pytest.mark.parametrize('last_rows', ['new_page', 'repeated_page', 'empty'])
def test_changed_version_invalidates_even_repeated_or_empty_last_page(last_rows):
    changed = [False]
    def handle(request):
        page = int(request.url.params['page'])
        data = sheet(1 if last_rows == 'repeated_page' else page, version=8 if changed[0] else 7)
        if changed[0] and last_rows == 'empty':
            data['rows'] = []
        return httpx.Response(200, json=data)
    source = adapter(handle)
    first = source.pull_comms_batch(SINCE, max_pages=1)
    saved = deepcopy(first.checkpoint)
    changed[0] = True
    with pytest.raises(ChangedSignalScan):
        source.pull_comms_batch(SINCE, first.checkpoint)
    assert first.checkpoint == saved


def test_legacy_unversioned_resume_requests_replay_before_http():
    source = adapter(lambda request: pytest.fail('Legacy progress must replay before reading page 2'))
    with pytest.raises(ChangedSignalScan, match='versioned replay'):
        source.pull_comms_batch(SINCE, {'page': 2, 'previous_ids': ['1']})


@pytest.mark.parametrize('checkpoint', [
    {'page': True, 'previous_ids': []}, {'page': -1, 'previous_ids': []},
    {'page': 2, 'previous_ids': [], 'sheet_version': True},
    {'page': 2, 'previous_ids': ['1'] * 101, 'sheet_version': 1},
    {'page': 10001, 'previous_ids': [], 'sheet_version': 1},
])
def test_invalid_or_unbounded_progress_never_calls_provider(checkpoint):
    with pytest.raises(ConnectorError):
        adapter(lambda request: pytest.fail('Invalid progress made an HTTP request')).pull_comms_batch(SINCE, checkpoint)


@pytest.mark.parametrize('payload', [
    [], {'id': 999}, {'id': 123, 'rows': []}, {'id': 123, 'version': True, 'rows': []},
    {'id': 123, 'version': 1}, {'id': 123, 'version': 1, 'rows': {}},
    {'id': 123, 'version': 1, 'rows': [{'id': 1}]},
    {'id': 123, 'version': 1, 'rows': [sheet(1)['rows'][0]] * 2},
])
def test_malformed_pages_cannot_claim_successful_empty_import(payload):
    with pytest.raises(ConnectorError):
        adapter(lambda request: httpx.Response(200, json=payload)).pull_comms_batch(SINCE)


@pytest.mark.parametrize('status', [302, 401, 403, 429, 500])
def test_provider_errors_are_not_version_changes_or_redirected(status):
    calls = []
    def handle(request):
        calls.append(request)
        return httpx.Response(status, headers={'Location': 'https://other.example/secret'},
                              json={'message': 'private provider response'})
    with pytest.raises(ConnectorError) as exc:
        adapter(handle).pull_comms_batch(SINCE)
    assert not isinstance(exc.value, ChangedSignalScan)
    assert 'private' not in str(exc.value) and len(calls) == 1


def connect(conn, org, owner, monkeypatch, handle):
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'smartsheet_signal', lambda config, credentials:
        SmartsheetSignalConnector(config, credentials, transport=httpx.MockTransport(handle)))
    cid = create_org_connector(conn, org, None, 'smartsheet_signal', 'signal',
                              config=dict(owner_user_id=owner, sheet_id=123), credentials={'access_token': 'test'})
    conn.execute('UPDATE org_connectors SET last_synced_at = %s WHERE id = %s', (SINCE, cid))
    return cid


def saved(conn, cid):
    return conn.execute('SELECT * FROM org_connectors WHERE id = %s', (cid,)).fetchone()


@pytest.mark.parametrize('during_first_batch', [False, True])
def test_sheet_changes_queue_one_replay_without_advancing_watermark(
    pg_conn, org_id, member_id, monkeypatch, during_first_batch,
):
    calls, version = [], [7]
    def handle(request):
        page = int(request.url.params['page'])
        calls.append(page)
        if during_first_batch and len(calls) == 2:
            version[0] = 8
        return httpx.Response(200, json=sheet(page, version=version[0]))
    cid = connect(pg_conn, org_id, member_id, monkeypatch, handle)
    first = sync_native_signals(pg_conn, org_id, cid)
    if not during_first_batch:
        assert first['messages_created'] == 500 and not first['sync_complete']
        version[0] = 8
        first = sync_native_signals(pg_conn, org_id, cid)
        assert calls == [1, 2, 3, 4, 5, 6]
    else:
        assert calls == [1, 2]  # no immediate retry, and no mixed-version evidence committed
    assert first['cursor_restarted'] and first['messages_created'] == 0 and not first['sync_complete']
    reset = saved(pg_conn, cid)
    assert reset['last_synced_at'] == SINCE
    progress = json.loads(decrypt_text(reset['signal_sync_checkpoint']))
    assert progress['provider'] == {} and progress['recovery_count'] == 1
    assert progress['since'] == SINCE.isoformat()
    assert pg_conn.execute('SELECT 1 FROM pending_connector_syncs WHERE org_connector_id = %s', (cid,)).fetchone()
    replay = sync_native_signals(pg_conn, org_id, cid)
    assert replay['messages_created'] == (500 if during_first_batch else 0)
    assert replay['messages_skipped_duplicate'] == (0 if during_first_batch else 500)
    assert not replay['sync_complete']
    assert sync_native_signals(pg_conn, org_id, cid)['sync_complete']
    assert saved(pg_conn, cid)['last_synced_at'] == datetime.fromisoformat(progress['started_at'])
    rows = pg_conn.execute('SELECT id, is_personal, owner_user_id, source_url FROM inbox_messages '
                           'WHERE external_source = %s', (cid,)).fetchall()
    assert len(rows) == 601 and all(r['is_personal'] and str(r['owner_user_id']) == member_id for r in rows)
    ids = [str(r['id']) for r in rows]
    assert can_read_messages(pg_conn, org_id, member_id, ids)
    assert not can_read_messages(pg_conn, org_id, 'another-person', ids)
    assert all(r['source_url'].startswith('https://app.smartsheet.com/') for r in rows)


def test_repeated_sheet_changes_preserve_progress_until_owner_restart(pg_conn, org_id, member_id, monkeypatch):
    version, calls = [7], []
    def handle(request):
        calls.append(int(request.url.params['page']))
        return httpx.Response(200, json=sheet(calls[-1], version=version[0]))
    cid = connect(pg_conn, org_id, member_id, monkeypatch, handle)
    sync_native_signals(pg_conn, org_id, cid)
    version[0] += 1
    assert sync_native_signals(pg_conn, org_id, cid)['cursor_restarted']
    sync_native_signals(pg_conn, org_id, cid)
    before = saved(pg_conn, cid)
    version[0] += 1
    with pytest.raises(ConnectorError, match='recovery limit'):
        sync_native_signals(pg_conn, org_id, cid)
    assert saved(pg_conn, cid) == before and before['last_synced_at'] == SINCE
    assert calls == [1, 2, 3, 4, 5, 6, 1, 2, 3, 4, 5, 6]
    assert restart_native_import(pg_conn, org_id, cid, actor_user_id=member_id)
    assert not sync_native_signals(pg_conn, org_id, cid)['sync_complete']
    assert sync_native_signals(pg_conn, org_id, cid)['sync_complete']


def test_smartsheet_evidence_write_failure_rolls_back_versioned_progress(pg_conn, org_id, member_id, monkeypatch):
    from pmo_agents.connectors import tools
    cid = connect(pg_conn, org_id, member_id, monkeypatch,
                  lambda request: httpx.Response(200, json=sheet(int(request.url.params['page']))))
    sync_native_signals(pg_conn, org_id, cid)
    before = saved(pg_conn, cid)
    original, writes = tools.insert_inbox_message_from_external, []
    def fail_after_one(*args, **kwargs):
        writes.append(1)
        if len(writes) == 2:
            raise RuntimeError('write failed')
        return original(*args, **kwargs)
    monkeypatch.setattr(tools, 'insert_inbox_message_from_external', fail_after_one)
    with pytest.raises(RuntimeError, match='write failed'):
        sync_native_signals(pg_conn, org_id, cid)
    assert saved(pg_conn, cid) == before
    assert pg_conn.execute('SELECT count(*) AS n FROM inbox_messages WHERE external_source = %s', (cid,)).fetchone()['n'] == 500
    monkeypatch.setattr(tools, 'insert_inbox_message_from_external', original)
    assert sync_native_signals(pg_conn, org_id, cid)['messages_created'] == 101
