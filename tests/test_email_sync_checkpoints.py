from datetime import datetime, timedelta, timezone
import json

import httpx
import pytest

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.email_sync.base import EmailBatch, EmailMessage
from pmo_agents.email_sync.gmail_client import GmailClient
from pmo_agents.email_sync.outlook_client import OutlookClient
from pmo_agents.email_sync import tools
from pmo_agents.encryption import decrypt_text
from tests.fixtures.email_sync_fixtures import FakeEmailClient

SINCE = datetime(2026, 9, 30, tzinfo=timezone.utc)


def transport(monkeypatch, handle):
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kw: original(transport=httpx.MockTransport(handle), **kw))


def test_gmail_resumes_mid_page_and_beyond_old_cap(monkeypatch):
    requests = []
    def handle(request):
        requests.append(str(request.url))
        if request.url.path.endswith('/messages'):
            assert request.url.params['q'] == f'after:{int(SINCE.timestamp())}'
            page = int(request.url.params.get('pageToken', 0))
            return httpx.Response(200, json={'messages': [{'id': f'{page}-{i}'} for i in range(2)],
                **({'nextPageToken': str(page + 1)} if page < 104 else {})})
        return httpx.Response(200, json={'id': request.url.path.rsplit('/', 1)[1], 'internalDate': '1790812800000'})
    transport(monkeypatch, handle)
    adapter = GmailClient()
    first = adapter.list_messages_batch('token', SINCE, max_requests=2)
    assert first.checkpoint['pending'] == ['0-1'] and len(first.messages) == 1
    checkpoint = first.checkpoint
    messages = first.messages[:]
    while checkpoint is not None:
        before = len(requests)
        batch = adapter.list_messages_batch('token', SINCE, checkpoint, max_requests=4)
        assert len(requests) - before <= 4
        messages.extend(batch.messages)
        checkpoint = batch.checkpoint
    assert len(requests) == 315 and len({m.external_id for m in messages}) == 210
    assert first.checkpoint['pending'] == ['0-1']  # adapters do not mutate callers' saved state


def test_gmail_missing_message_does_not_block_the_rest_of_the_page(monkeypatch):
    def handle(request):
        if request.url.path.endswith('/messages'):
            return httpx.Response(200, json={'messages': [{'id': 'gone'}, {'id': 'live'}]})
        if request.url.path.endswith('/gone'):
            return httpx.Response(404)
        return httpx.Response(200, json={'id': 'live'})
    transport(monkeypatch, handle)
    batch = GmailClient().list_messages_batch('token', None)
    assert batch.checkpoint is None and [m.external_id for m in batch.messages] == ['live']


def test_gmail_repeated_token_is_detected_across_batches(monkeypatch):
    transport(monkeypatch, lambda r: httpx.Response(200, json={'messages': [], 'nextPageToken': 'same'}))
    adapter = GmailClient()
    first = adapter.list_messages_batch('token', None, max_requests=1)
    second = adapter.list_messages_batch('token', None, first.checkpoint, max_requests=1)
    with pytest.raises(ConnectorError, match='repeated'):
        adapter.list_messages_batch('token', None, second.checkpoint)


def test_outlook_preserves_opaque_link_across_more_than_100_pages(monkeypatch):
    requests = []
    base = 'https://graph.microsoft.com/v1.0/me/messages'
    def handle(request):
        requests.append(request)
        page = int(request.url.params.get('$skip', 0))
        if page:
            assert set(request.url.params) == {'$skip', 'opaque'}
            assert request.url.params['opaque'] == 'a+b/c=='
        else:
            assert 'receivedDateTime ge' in request.url.params['$filter']
        return httpx.Response(200, json={'value': [{'id': str(page), 'receivedDateTime': '2026-10-01T00:00:00Z',
            'body': {'contentType': 'text', 'content': 'Full body'}}],
            **({'@odata.nextLink': base + f'?$skip={page+1}&opaque=a%2Bb%2Fc%3D%3D'} if page < 104 else {})})
    transport(monkeypatch, handle)
    adapter = OutlookClient()
    checkpoint = None
    messages = []
    while True:
        before = len(requests)
        batch = adapter.list_messages_batch('token', SINCE, checkpoint, max_pages=2)
        assert len(requests) - before <= 2
        messages.extend(batch.messages)
        checkpoint = batch.checkpoint
        if checkpoint is None:
            break
    assert len(requests) == len(messages) == 105
    assert all(m.body == 'Full body' for m in messages)


@pytest.mark.parametrize('url', ['https://evil.example/v1.0/me/messages',
                                'https://graph.microsoft.com/v1.0/users/other/messages'])
def test_outlook_rejects_unsafe_resumed_link_before_any_request(monkeypatch, url):
    transport(monkeypatch, lambda r: pytest.fail('unsafe cursor made an HTTP request'))
    with pytest.raises(ConnectorError, match='unsafe'):
        OutlookClient().list_messages_batch('token', None, dict(url=url, initial=False, seen=[]))


def connect(conn, user, email='one@example.com'):
    return tools.create_connection(conn, user, 'google',
        dict(access_token='access', refresh_token='refresh', expires_in=3600), email)


def state(conn, org, cid):
    return conn.execute('SELECT * FROM email_signal_sync_states WHERE org_id = %s AND connection_id = %s',
                        (org, cid)).fetchone()


class PagedEmail(FakeEmailClient):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.fail = False

    def list_messages_batch(self, access_token, since, checkpoint=None):
        self.calls.append((access_token, since, checkpoint))
        if self.fail:
            raise ConnectorError('Provider unavailable')
        ids = ['one', 'two'] if checkpoint is None else ['two', 'three', 'four']
        return EmailBatch([EmailMessage(mid, 'Subject', 'sender@example.com', mid, SINCE) for mid in ids],
                          {'page': 'sensitive-provider-cursor'} if checkpoint is None else None)


@pytest.mark.parametrize('failure', ['provider', 'write'])
def test_email_evidence_and_progress_are_atomic_and_retry_deduplicates(pg_conn, org_id, member_id, monkeypatch, failure):
    cid = connect(pg_conn, member_id)
    client = PagedEmail()
    first = tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert first == dict(pulled=2, skipped_duplicate=0, sync_complete=False)
    saved = state(pg_conn, org_id, cid)
    assert saved['last_synced_at'] is None and 'sensitive' not in saved['checkpoint']
    progress = json.loads(decrypt_text(saved['checkpoint']))
    original = tools.insert_inbox_message_from_external
    writes = [0]
    def broken_insert(*args, **kwargs):
        writes[0] += 1
        if writes[0] == 3:
            raise RuntimeError('write failed')
        return original(*args, **kwargs)
    if failure == 'write':
        monkeypatch.setattr(tools, 'insert_inbox_message_from_external', broken_insert)
    else:
        client.fail = True
    with pytest.raises((RuntimeError, ConnectorError)):
        tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert state(pg_conn, org_id, cid) == saved
    assert pg_conn.execute('SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s', (org_id,)).fetchone()['n'] == 2
    client.fail = False
    monkeypatch.setattr(tools, 'insert_inbox_message_from_external', original)
    done = tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert done == dict(pulled=2, skipped_duplicate=1, sync_complete=True)
    assert state(pg_conn, org_id, cid)['checkpoint'] is None
    assert state(pg_conn, org_id, cid)['last_synced_at'] == datetime.fromisoformat(progress['started_at'])
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert client.calls[-1][1] == datetime.fromisoformat(progress['started_at']) - timedelta(minutes=5)


def test_progress_is_per_org_and_global_watermark_never_skips_another_org(pg_conn, org_id, member_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (other, member_id))
    cid = connect(pg_conn, member_id)
    client = PagedEmail()
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert tools.fetch_connection(pg_conn, member_id, cid)['last_synced_at'] is not None
    tools.pull_emails_as_signal(pg_conn, other, member_id, cid, client)
    assert client.calls[-1][1:] == (None, None)
    assert state(pg_conn, org_id, cid)['checkpoint'] is None
    assert state(pg_conn, other, cid)['checkpoint'] is not None
    rows = pg_conn.execute('SELECT org_id, count(*) AS n FROM inbox_messages GROUP BY org_id').fetchall()
    assert {str(r['org_id']): r['n'] for r in rows} == {org_id: 4, other: 2}


def test_refresh_and_same_account_reconnect_preserve_progress_but_account_change_resets(pg_conn, org_id, member_id):
    cid = connect(pg_conn, member_id)
    client = PagedEmail()
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    pg_conn.execute("UPDATE user_email_connections SET token_expires_at = now() - interval '1 day' WHERE id = %s", (cid,))
    tools.get_valid_access_token(pg_conn, tools.fetch_connection(pg_conn, member_id, cid), client)
    assert connect(pg_conn, member_id, ' ONE@example.com ') == cid
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert client.calls[-1][2] == {'page': 'sensitive-provider-cursor'}
    assert connect(pg_conn, member_id, 'two@example.com') == cid
    assert tools.fetch_signal_connections_for_user(pg_conn, org_id, member_id)[0]['last_synced_at'] is None
    result = tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert client.calls[-1][1:] == (None, None) and result['pulled'] == 2
    assert pg_conn.execute('SELECT count(DISTINCT external_source) AS n FROM inbox_messages WHERE org_id = %s',
                           (org_id,)).fetchone()['n'] == 2


def test_departed_owner_cannot_read_or_refresh_mailbox(pg_conn, org_id, member_id):
    cid = connect(pg_conn, member_id)
    client = PagedEmail()
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    saved = state(pg_conn, org_id, cid)
    pg_conn.execute('DELETE FROM user_orgs WHERE org_id = %s AND user_id = %s', (org_id, member_id))
    pg_conn.execute("UPDATE user_email_connections SET token_expires_at = now() - interval '1 day' WHERE id = %s", (cid,))
    with pytest.raises(ValueError, match='belong'):
        tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert len(client.calls) == 1 and client.refresh_calls == []
    assert state(pg_conn, org_id, cid) == saved


def test_worker_continues_explicit_multi_org_imports_subject_to_gates(pg_conn, org_id, member_id):
    from pmo_agents.entitlements import grant_entitlement
    from pmo_agents.worker.jobs import build_catalog, JobContext
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (other, member_id))
    for org in (org_id, other):
        grant_entitlement(pg_conn, org, 'project_signals')
        pg_conn.execute('UPDATE orgs SET automation_enabled = true WHERE id = %s', (org,))
    cid = connect(pg_conn, member_id)
    client = PagedEmail()
    ctx = JobContext(email_clients={'google': client})
    jobs = {j.name: j for j in build_catalog()}
    job = jobs['email_continue']
    assert jobs['email_pull'].list_scopes(pg_conn) == []  # no automatic org guess
    assert job.list_scopes(pg_conn) == []
    for org in (org_id, other):
        tools.pull_emails_as_signal(pg_conn, org, member_id, cid, client)
    scopes = job.list_scopes(pg_conn)
    assert {s.key for s in scopes} == {f'{org_id}:{cid}', f'{other}:{cid}'}
    pg_conn.execute('UPDATE orgs SET automation_enabled = false WHERE id = %s', (org_id,))
    assert {s.org_id for s in job.list_scopes(pg_conn)} == {other}
    pg_conn.execute('UPDATE org_entitlements SET enabled = false WHERE org_id = %s', (other,))
    assert job.list_scopes(pg_conn) == []
    pg_conn.execute('UPDATE orgs SET automation_enabled = true WHERE id = %s', (org_id,))
    scope = job.list_scopes(pg_conn)[0]
    assert job.prepare(pg_conn, scope, ctx) is None
    assert job.run(pg_conn, scope, ctx)['sync_complete']
    calls = len(client.calls)
    assert job.run(pg_conn, scope, ctx)['sync_complete']  # stale pending work cannot start a new scan
    assert len(client.calls) == calls and job.list_scopes(pg_conn) == []


def test_sources_only_exposes_owners_org_progress_without_credentials(pg_conn, org_id, member_id):
    from webapp.today_context import sources_context as _sources_context
    cid = connect(pg_conn, member_id)
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, PagedEmail())
    visible = _sources_context(pg_conn, org_id, {'id': member_id})['email_connections']
    assert len(visible) == 1 and visible[0]['import_in_progress']
    assert not {'checkpoint', 'access_token', 'refresh_token'} & visible[0].keys()
    other = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('other@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org_id, other))
    assert _sources_context(pg_conn, org_id, {'id': other})['email_connections'] == []


def test_explicit_restart_replays_without_losing_evidence_or_other_org_progress(pg_conn, org_id, member_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (other, member_id))
    cid = connect(pg_conn, member_id)
    client = PagedEmail()
    assert not tools.restart_signal_import(pg_conn, org_id, member_id, cid)  # cannot schedule a fresh scan
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    watermark = state(pg_conn, org_id, cid)['last_synced_at']
    assert not tools.restart_signal_import(pg_conn, org_id, member_id, cid)  # completed means completed
    for org in (org_id, other):
        tools.pull_emails_as_signal(pg_conn, org, member_id, cid, client)
    other_state = state(pg_conn, other, cid)
    # Corrupt/expired progress can be discarded explicitly without decrypting it or calling a provider.
    pg_conn.execute("UPDATE email_signal_sync_states SET checkpoint = 'invalid' WHERE org_id = %s", (org_id,))
    assert tools.restart_signal_import(pg_conn, org_id, member_id, cid)
    assert state(pg_conn, org_id, cid)['last_synced_at'] == watermark
    assert state(pg_conn, other, cid) == other_state
    replay = tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert replay == dict(pulled=0, skipped_duplicate=2, sync_complete=False)
    assert client.calls[-1][1:] == (watermark - timedelta(minutes=5), None)
    assert tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)['sync_complete']
    assert pg_conn.execute('SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s', (org_id,)).fetchone()['n'] == 4


def test_checkpoint_copy_and_nonowner_restart_are_rejected(pg_conn, org_id, member_id):
    cid = connect(pg_conn, member_id)
    client = PagedEmail()
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    saved = state(pg_conn, org_id, cid)
    stranger = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('stranger@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id, is_owner) VALUES (%s, %s, true)', (org_id, stranger))
    with pytest.raises(ValueError, match='no such'):
        tools.restart_signal_import(pg_conn, org_id, stranger, cid)
    assert state(pg_conn, org_id, cid) == saved
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (other, member_id))
    pg_conn.execute('INSERT INTO email_signal_sync_states (org_id, connection_id, checkpoint) VALUES (%s, %s, %s)',
                   (other, cid, saved['checkpoint']))
    with pytest.raises(ValueError, match='does not belong'):
        tools.pull_emails_as_signal(pg_conn, other, member_id, cid, client)
    assert len(client.calls) == 1
