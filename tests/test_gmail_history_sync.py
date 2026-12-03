from datetime import datetime, timezone
import json

import httpx
import pytest

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.email_sync.base import EmailBatch, EmailMessage
from pmo_agents.email_sync.errors import ExpiredEmailCursor
from pmo_agents.email_sync.gmail_client import GmailClient
from pmo_agents.email_sync import tools
from pmo_agents.encryption import decrypt_text
from tests.fixtures.email_sync_fixtures import FakeEmailClient
from tests.test_email_sync_checkpoints import connect, state, transport

AT = datetime(2026, 9, 30, tzinfo=timezone.utc)


def detail(message_id, date='1790726400000'):
    return httpx.Response(200, json={'id': message_id, 'internalDate': date,
        'payload': {'headers': [{'name': 'Subject', 'value': 'Source evidence'}]}})


def test_full_bootstrap_captures_history_before_paging_and_counts_every_request(monkeypatch):
    requests = []
    def handle(request):
        requests.append(request)
        if request.url.path.endswith('/profile'):
            return httpx.Response(200, json={'historyId': '100'})
        if request.url.path.endswith('/messages'):
            assert 'q' not in request.url.params  # full replay includes old-dated additions
            return httpx.Response(200, json={'messages': [{'id': 'one'}, {'id': 'two'}]})
        return detail(request.url.path.rsplit('/', 1)[1])
    transport(monkeypatch, handle)
    client = GmailClient()
    first = client.list_changes_batch('token', AT, max_requests=1)
    assert len(requests) == 1 and first.completed_state is None
    second = client.list_changes_batch('token', AT, first.checkpoint, max_requests=2)
    assert len(requests) == 3 and [m.external_id for m in second.messages] == ['one']
    assert second.checkpoint['paging']['pending'] == ['two'] and second.completed_state is None
    done = client.list_changes_batch('token', AT, second.checkpoint, max_requests=1)
    assert len(requests) == 4 and [m.external_id for m in done.messages] == ['two']
    assert done.checkpoint is None and done.completed_state == {'history_id': '100'}
    assert second.checkpoint['paging']['pending'] == ['two']  # no caller checkpoint mutation


def test_incremental_history_preserves_baseline_across_105_pages_and_ignores_other_changes(monkeypatch):
    requests = []
    def handle(request):
        requests.append(request)
        if request.url.path.endswith('/history'):
            assert request.url.params['startHistoryId'] == '100'
            assert request.url.params['historyTypes'] == 'messageAdded'
            assert 'q' not in request.url.params
            page = int(request.url.params.get('pageToken', '0'))
            return httpx.Response(200, json={'historyId': str(200 + page), 'history': [{
                'messages': [{'id': 'ignored'}], 'messagesDeleted': [{'message': {'id': 'deleted'}}],
                'labelsAdded': [{'message': {'id': 'label'}}],
                'messagesAdded': [{'message': {'id': str(page)}}, {'message': {'id': str(page)}}]}],
                **({'nextPageToken': str(page + 1)} if page < 104 else {})})
        return detail(request.url.path.rsplit('/', 1)[1], '946684800000')  # 2000, newly added now
    transport(monkeypatch, handle)
    client = GmailClient()
    checkpoint = None
    messages = []
    while True:
        before = len(requests)
        batch = client.list_changes_batch('token', AT, checkpoint, {'history_id': '100'}, max_requests=3)
        assert len(requests) - before <= 3
        messages.extend(batch.messages)
        checkpoint = batch.checkpoint
        if checkpoint is None:
            break
        assert batch.completed_state is None
    assert len(requests) == 210 and len(messages) == 105
    assert all(m.occurred_at.year == 2000 for m in messages)
    assert batch.completed_state == {'history_id': '304'}


def test_history_missing_detail_does_not_expire_cursor_and_pending_reads_complete_first(monkeypatch):
    def handle(request):
        if request.url.path.endswith('/history'):
            return httpx.Response(200, json={'historyId': '200', 'history': [
                {'messagesAdded': [{'message': {'id': 'gone'}}, {'message': {'id': 'live'}}]}]})
        return httpx.Response(404) if request.url.path.endswith('/gone') else detail('live')
    transport(monkeypatch, handle)
    client = GmailClient()
    first = client.list_changes_batch('token', AT, completed_state={'history_id': '100'}, max_requests=2)
    assert first.messages == [] and first.completed_state is None
    assert first.checkpoint['pending'] == ['live']
    done = client.list_changes_batch('token', AT, first.checkpoint, max_requests=1)
    assert done.completed_state == {'history_id': '200'} and done.checkpoint is None
    assert [m.external_id for m in done.messages] == ['live']


def test_history_page_loop_is_detected_across_invocations(monkeypatch):
    transport(monkeypatch, lambda r: httpx.Response(200, json={'historyId': '101', 'nextPageToken': 'same'}))
    client = GmailClient()
    first = client.list_changes_batch('token', AT, completed_state={'history_id': '100'}, max_requests=1)
    second = client.list_changes_batch('token', AT, first.checkpoint, max_requests=1)
    with pytest.raises(ConnectorError, match='repeated'):
        client.list_changes_batch('token', AT, second.checkpoint)


@pytest.mark.parametrize('status', [400, 401, 403, 429, 500, 302])
def test_non_expiration_history_errors_never_trigger_recovery_or_echo_provider_secrets(monkeypatch, status):
    transport(monkeypatch, lambda r: httpx.Response(status,
        json={'error': {'message': 'secret token and email content'}}, headers={'Location': 'https://evil.example'}))
    with pytest.raises(ConnectorError) as exc:
        GmailClient().list_changes_batch('token', AT, completed_state={'history_id': '100'})
    assert not isinstance(exc.value, ExpiredEmailCursor)
    assert 'secret' not in str(exc.value) and 'evil' not in str(exc.value)


def test_only_history_404_is_documented_expiration(monkeypatch):
    transport(monkeypatch, lambda r: httpx.Response(404))
    with pytest.raises(ExpiredEmailCursor):
        GmailClient().list_changes_batch('token', AT, completed_state={'history_id': '100'})
    with pytest.raises(ConnectorError) as exc:
        GmailClient().list_changes_batch('token', AT)
    assert not isinstance(exc.value, ExpiredEmailCursor)  # profile 404 is not history expiration
    with pytest.raises(ConnectorError) as exc:
        GmailClient().list_changes_batch('token', AT, {'kind': 'full', 'history_id': '100', 'paging': None})
    assert not isinstance(exc.value, ExpiredEmailCursor)  # message list 404 is not expiration


@pytest.mark.parametrize('history_id', [None, '', 100, 'token/path', '1' * 65])
def test_invalid_saved_history_never_makes_a_provider_request(monkeypatch, history_id):
    transport(monkeypatch, lambda r: pytest.fail('invalid history ID made a request'))
    with pytest.raises(ConnectorError, match='invalid history'):
        GmailClient().list_changes_batch('token', AT, completed_state={'history_id': history_id})


def test_legacy_paging_finishes_before_bootstrapping_a_history_cursor(monkeypatch):
    calls = []
    def handle(request):
        calls.append(request)
        assert request.url.path.endswith('/old')
        return detail('old')
    transport(monkeypatch, handle)
    checkpoint = dict(pending=['old'], token=None, initial=False, seen=[])
    batch = GmailClient().list_changes_batch('token', AT, checkpoint, max_requests=1)
    assert batch.checkpoint is None and batch.completed_state is None and len(calls) == 1


@pytest.mark.parametrize('scan', ['full', 'history'])
def test_default_request_budget_includes_bootstrap_and_pending_details(monkeypatch, scan):
    requests = []
    def handle(request):
        requests.append(request)
        if request.url.path.endswith('/profile'):
            return httpx.Response(200, json={'historyId': '100'})
        if request.url.path.endswith('/messages'):
            return httpx.Response(200, json={'messages': [{'id': str(i)} for i in range(30)]})
        if request.url.path.endswith('/history'):
            return httpx.Response(200, json={'historyId': '200', 'history': [
                {'messagesAdded': [{'message': {'id': str(i)}} for i in range(30)]}]})
        return detail(request.url.path.rsplit('/', 1)[1])
    transport(monkeypatch, handle)
    batch = GmailClient().list_changes_batch('token', AT,
        completed_state={'history_id': '100'} if scan == 'history' else None)
    assert len(requests) == 25 and batch.completed_state is None and batch.checkpoint is not None
    assert len(batch.messages) == (23 if scan == 'full' else 24)


def test_invalid_history_response_does_not_advance_the_cursor(monkeypatch):
    transport(monkeypatch, lambda r: httpx.Response(200, json={'history': [], 'historyId': 'provider-secret'}))
    with pytest.raises(ConnectorError, match='invalid history') as exc:
        GmailClient().list_changes_batch('token', AT, completed_state={'history_id': '100'})
    assert 'provider-secret' not in str(exc.value)


class SmallGmail(GmailClient):
    def list_changes_batch(self, access_token, since, checkpoint=None, completed_state=None):
        return super().list_changes_batch(access_token, since, checkpoint, completed_state, max_requests=2)


def test_expired_history_replays_on_next_invocation_with_original_watermark_and_personal_evidence(
    pg_conn, org_id, member_id, monkeypatch,
):
    cid = connect(pg_conn, member_id)
    mode = ['initial']
    requests = []
    def handle(request):
        requests.append(request)
        if request.url.path.endswith('/profile'):
            return httpx.Response(200, json={'historyId': '100' if mode[0] == 'initial' else '200'})
        if request.url.path.endswith('/messages'):
            assert 'q' not in request.url.params
            ids = ['one'] if mode[0] == 'initial' else ['one', 'two', 'three']
            return httpx.Response(200, json={'messages': [{'id': mid} for mid in ids]})
        if request.url.path.endswith('/history'):
            if request.url.params.get('pageToken'):
                return httpx.Response(404)
            return httpx.Response(200, json={'historyId': '150', 'nextPageToken': 'expires', 'history': [
                {'messagesAdded': [{'message': {'id': 'two'}}]}]})
        return detail(request.url.path.rsplit('/', 1)[1])
    transport(monkeypatch, handle)
    client = SmallGmail()
    assert not tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)['sync_complete']
    assert tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)['sync_complete']
    completed = state(pg_conn, org_id, cid)
    assert json.loads(decrypt_text(completed['completed_provider_state']))['provider'] == {'history_id': '100'}
    mode[0] = 'incremental'
    assert tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)['pulled'] == 1
    progress = json.loads(decrypt_text(state(pg_conn, org_id, cid)['checkpoint']))
    before = len(requests)
    expired = tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client, require_pending=True)
    assert expired == dict(pulled=0, skipped_duplicate=0, sync_complete=False, cursor_restarted=True)
    assert len(requests) == before + 1  # no hidden second scan/request budget on failure
    saved = state(pg_conn, org_id, cid)
    restart = json.loads(decrypt_text(saved['checkpoint']))
    assert restart['provider'] == {'kind': 'bootstrap'} and restart['recovery_count'] == 1
    assert restart['started_at'] == progress['started_at'] and restart['since'] == progress['since']
    assert saved['completed_provider_state'] == completed['completed_provider_state']
    assert saved['last_synced_at'] == completed['last_synced_at']
    while True:
        before = len(requests)
        result = tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client, require_pending=True)
        assert len(requests) - before <= 2
        if result['sync_complete']:
            break
    done = state(pg_conn, org_id, cid)
    assert done['last_synced_at'] == datetime.fromisoformat(progress['started_at'])
    assert json.loads(decrypt_text(done['completed_provider_state']))['provider'] == {'history_id': '200'}
    messages = pg_conn.execute('SELECT is_personal, owner_user_id FROM inbox_messages WHERE org_id = %s', (org_id,)).fetchall()
    assert len(messages) == 3 and all(m['is_personal'] and str(m['owner_user_id']) == member_id for m in messages)


class HistoryEmail(FakeEmailClient):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.error = None
        self.pending = False

    def list_changes_batch(self, token, since, checkpoint, completed_state):
        self.calls.append((since, checkpoint, completed_state))
        if self.error:
            raise self.error
        ids = ['one'] if completed_state is None else ['two', 'three']
        return EmailBatch([EmailMessage(mid, 'Subject', 'sender', mid, AT) for mid in ids],
                          {'kind': 'history'} if self.pending else None,
                          None if self.pending else {'history_id': '100' if completed_state is None else '200'})


@pytest.mark.parametrize('failure', ['provider', 'write'])
def test_history_cursor_commits_with_evidence_only_and_failed_batch_can_retry(
    pg_conn, org_id, member_id, monkeypatch, failure,
):
    cid = connect(pg_conn, member_id)
    client = HistoryEmail()
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    saved = state(pg_conn, org_id, cid)
    original = tools.insert_inbox_message_from_external
    writes = [0]
    def broken(*args, **kw):
        writes[0] += 1
        if writes[0] == 2:
            raise RuntimeError('write failed')
        return original(*args, **kw)
    if failure == 'write':
        monkeypatch.setattr(tools, 'insert_inbox_message_from_external', broken)
    else:
        client.error = ConnectorError('Provider unavailable')
    with pytest.raises((RuntimeError, ConnectorError)):
        tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert state(pg_conn, org_id, cid) == saved
    assert pg_conn.execute('SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s', (org_id,)).fetchone()['n'] == 1
    client.error = None
    monkeypatch.setattr(tools, 'insert_inbox_message_from_external', original)
    assert tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)['pulled'] == 2
    assert json.loads(decrypt_text(state(pg_conn, org_id, cid)['completed_provider_state']))['provider']['history_id'] == '200'


def test_completed_history_is_scoped_encrypted_and_account_changes_invalidate_it(pg_conn, org_id, member_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (other, member_id))
    cid = connect(pg_conn, member_id)
    client = HistoryEmail()
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    original = state(pg_conn, org_id, cid)
    assert 'history_id' not in original['completed_provider_state']
    tools.pull_emails_as_signal(pg_conn, other, member_id, cid, client)
    assert client.calls[-1][2] is None  # another org does not inherit the completed cursor
    pg_conn.execute('UPDATE email_signal_sync_states SET completed_provider_state = %s WHERE org_id = %s',
                    (original['completed_provider_state'], other))
    with pytest.raises(ValueError, match='does not belong'):
        tools.pull_emails_as_signal(pg_conn, other, member_id, cid, client)
    assert len(client.calls) == 2
    assert connect(pg_conn, member_id, ' ONE@example.com ') == cid
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert client.calls[-1][2] == {'history_id': '100'}
    assert connect(pg_conn, member_id, 'new@example.com') == cid
    tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert client.calls[-1][1:] == (None, None)
    metadata = tools.fetch_signal_connections_for_user(pg_conn, org_id, member_id)[0]
    assert not {'checkpoint', 'completed_provider_state', 'access_token', 'refresh_token'} & metadata.keys()
    pg_conn.execute('DELETE FROM user_orgs WHERE org_id = %s AND user_id = %s', (org_id, member_id))
    calls = len(client.calls)
    with pytest.raises(ValueError, match='belong'):
        tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert len(client.calls) == calls


def test_recovery_budget_and_explicit_restart_preserve_other_org_state(pg_conn, org_id, member_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (other, member_id))
    cid = connect(pg_conn, member_id)
    client = HistoryEmail()
    for org in (org_id, other):
        tools.pull_emails_as_signal(pg_conn, org, member_id, cid, client)
    original = state(pg_conn, org_id, cid)
    other_state = state(pg_conn, other, cid)
    client.error = ExpiredEmailCursor('History expired')
    assert tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)['cursor_restarted']
    saved = state(pg_conn, org_id, cid)
    with pytest.raises(ConnectorError, match='recovery limit'):
        tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert state(pg_conn, org_id, cid) == saved
    assert saved['last_synced_at'] == original['last_synced_at']
    assert tools.restart_signal_import(pg_conn, org_id, member_id, cid)
    assert state(pg_conn, other, cid) == other_state
    restarted = state(pg_conn, org_id, cid)
    assert restarted['completed_provider_state'] is None and restarted['last_synced_at'] == original['last_synced_at']
    client.error = None
    replay = tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client, require_pending=True)
    assert replay['skipped_duplicate'] == 1 and client.calls[-1][2] is None


def test_expiration_without_any_previous_scan_cannot_create_progress(pg_conn, org_id, member_id):
    cid = connect(pg_conn, member_id)
    client = HistoryEmail()
    client.error = ExpiredEmailCursor('History expired')
    with pytest.raises(ExpiredEmailCursor):
        tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert state(pg_conn, org_id, cid) is None
