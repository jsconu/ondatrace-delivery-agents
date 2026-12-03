from datetime import datetime, timezone
import base64

import httpx
import pytest

from pmo_agents.connectors.native_signals import (
    TeamsSignalConnector, SalesforceSignalConnector, SmartsheetSignalConnector,
)
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.read_http import pages
from pmo_agents.connectors.sync import sync_signal_messages
from pmo_agents.connectors.tools import create_org_connector
from pmo_agents.source_access import can_read_messages


def test_teams_threads_replies_paging_and_native_link():
    seen = []
    def handle(request):
        seen.append(str(request.url))
        assert request.method == 'GET'
        base = 'https://graph.microsoft.com/v1.0/teams/team/channels/channel/messages'
        if request.url.path.endswith('/replies'):
            return httpx.Response(200, json={'value': [{'id': 'reply', 'createdDateTime': '2026-10-01T01:00:00Z',
                'body': {'contentType': 'html', 'content': '<p>New commitment</p><script>bad()</script>'},
                'webUrl': 'https://teams.microsoft.com/l/message/reply'}]})
        if request.url.params.get('page'):
            return httpx.Response(200, json={'value': []})
        return httpx.Response(200, json={'value': [{'id': 'root', 'createdDateTime': '2026-09-01T00:00:00Z',
                    'body': {'contentType': 'text', 'content': 'Old root'}}], '@odata.nextLink': base + '?page=2'})
    adapter = TeamsSignalConnector({'team_id': 'team', 'channel_id': 'channel'}, {'access_token': 'test'}, transport=httpx.MockTransport(handle))
    messages = adapter.pull_comms(datetime(2026, 10, 1, tzinfo=timezone.utc))
    assert len(messages) == 1 and messages[0].body == 'New commitment'
    assert messages[0].source_url.endswith('/reply') and len(seen) == 3


def test_salesforce_opportunity_is_evidence_not_a_project_commitment():
    def handle(request):
        assert request.method == 'GET'
        if request.url.path.endswith('/next'):
            return httpx.Response(200, json={'records': [], 'done': True})
        assert 'LastModifiedDate >=' in request.url.params['q']
        return httpx.Response(200, json={'records': [{'Id': '006000000000001AAA', 'Name': 'Launch sale', 'StageName': 'Negotiation',
            'CloseDate': '2026-11-01', 'Amount': 12000, 'LastModifiedDate': '2026-10-01T00:00:00Z'}],
            'done': False, 'nextRecordsUrl': '/services/data/v60.0/query/next'})
    adapter = SalesforceSignalConnector({'instance_url': 'https://example.my.salesforce.com', 'api_version': 'v60.0'},
                                         {'access_token': 'test'}, transport=httpx.MockTransport(handle))
    row, = adapter.pull_comms(datetime(2026, 9, 30, tzinfo=timezone.utc))
    assert 'Opportunity close date: 2026-11-01' in row.body
    assert '/lightning/r/Opportunity/006000000000001AAA/view' in row.source_url
    assert not hasattr(adapter, 'send_message')



def test_smartsheet_rows_are_read_only_evidence_with_native_permalink():
    seen = []
    def handle(request):
        seen.append(request)
        assert request.method == 'GET'
        assert request.url.path == '/2.0/sheets/123'
        assert request.url.params['include'] == 'rowPermalink,writerInfo,objectValue'
        assert request.url.params['rowsModifiedSince'] == '2026-09-29T23:55:00+00:00'
        assert request.headers['authorization'] == 'Bearer test'
        return httpx.Response(200, json={
            'id': 123,
            'version': 1,
            'name': 'Customer Launch Plan',
            'columns': [
                {'id': 10, 'title': 'Task'},
                {'id': 11, 'title': 'Status'},
                {'id': 12, 'title': 'Owner'},
            ],
            'rows': [{
                'id': 9001,
                'rowNumber': 7,
                'modifiedAt': '2026-10-01T02:00:00Z',
                'modifiedBy': {'name': 'Laura', 'email': 'laura@example.com'},
                'permaLink': 'https://app.smartsheet.com/sheets/abc?rowId=9001',
                'cells': [
                    {'columnId': 10, 'value': 'SSO cutover'},
                    {'columnId': 11, 'displayValue': 'At Risk'},
                    {'columnId': 12, 'objectValue': {'objectType': 'CONTACT', 'email': 'owner@example.com'}},
                ],
            }],
        })

    adapter = SmartsheetSignalConnector(
        {'sheet_id': '123', 'region': 'us'},
        {'access_token': 'test'},
        transport=httpx.MockTransport(handle),
    )
    row, = adapter.pull_comms(datetime(2026, 9, 30, tzinfo=timezone.utc))
    assert row.external_id == '9001@2026-10-01T02:00:00Z'
    assert row.author == 'laura@example.com'
    assert 'Smartsheet: Customer Launch Plan' in row.body
    assert 'Task: SSO cutover' in row.body
    assert 'Status: At Risk' in row.body
    assert 'owner@example.com' in row.body
    assert row.source_url == 'https://app.smartsheet.com/sheets/abc?rowId=9001'
    assert len(seen) == 1


def test_smartsheet_repeated_last_page_terminates_without_duplicate_evidence():
    rows = [{
        'id': i,
        'rowNumber': i,
        'modifiedAt': '2026-10-01T02:00:00Z',
        'cells': [{'columnId': 10, 'value': f'Row {i}'}],
    } for i in range(1, 101)]
    pages_seen = []
    def handle(request):
        pages_seen.append(request.url.params['page'])
        return httpx.Response(200, json={
            'id': 123, 'version': 1, 'name': 'Plan', 'columns': [{'id': 10, 'title': 'Task'}],
            'rows': rows,
        })

    adapter = SmartsheetSignalConnector(
        {'sheet_id': 123}, {'access_token': 'test'}, transport=httpx.MockTransport(handle),
    )
    result = adapter.pull_comms(None)
    assert len(result) == 100
    assert pages_seen == ['1', '2']


@pytest.mark.parametrize('config, credentials', [
    ({'sheet_id': 'abc'}, {'access_token': 'x'}),
    ({'sheet_id': '123', 'region': 'moon'}, {'access_token': 'x'}),
    ({'sheet_id': '123'}, {'access_token': ''}),
])
def test_smartsheet_rejects_invalid_connection_settings(config, credentials):
    with pytest.raises(ConnectorError):
        SmartsheetSignalConnector(config, credentials)


@pytest.mark.parametrize('next_url', ['https://evil.example/steal', 'http://graph.microsoft.com/v1.0/messages',
                                     'https://graph.microsoft.com/v1.0/../admin', 'https://graph.microsoft.com/v1.0/messages'])
def test_pagination_rejects_foreign_or_repeated_links(next_url):
    seen = []
    def handle(request):
        seen.append(request)
        return httpx.Response(200, json={'value': [], '@odata.nextLink': next_url})
    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ConnectorError):
            list(pages(client, 'https://graph.microsoft.com/v1.0/messages', {'Authorization': 'Bearer secret'},
                       origin='https://graph.microsoft.com', prefix='/v1.0/'))
    assert len(seen) == 1


def test_native_sync_is_personal_idempotent_and_requires_member(pg_conn, org_id, member_id, monkeypatch):
    from pmo_agents.connectors.base import ExternalComm, SignalBatch
    from pmo_agents.connectors.registry import CONNECTOR_FACTORIES
    class Fake:
        def __init__(self, *args): pass
        def pull_comms_batch(self, since, checkpoint):
            return SignalBatch([ExternalComm('record@revision', 'Author', 'Evidence', datetime.now(timezone.utc))])
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'teams_signal', Fake)
    cid = create_org_connector(pg_conn, org_id, None, 'teams_signal', 'signal', config={'owner_user_id': member_id})
    assert sync_signal_messages(pg_conn, org_id, cid)['messages_created'] == 1
    assert sync_signal_messages(pg_conn, org_id, cid)['messages_skipped_duplicate'] == 1
    mid = str(pg_conn.execute('SELECT id FROM inbox_messages WHERE external_source = %s', (cid,)).fetchone()['id'])
    assert can_read_messages(pg_conn, org_id, member_id, [mid])
    assert not can_read_messages(pg_conn, org_id, 'another-person', [mid])
    pg_conn.execute('DELETE FROM user_orgs WHERE user_id = %s AND org_id = %s', (member_id, org_id))
    with pytest.raises(ValueError):
        sync_signal_messages(pg_conn, org_id, cid)


def test_gmail_nested_mime_prefers_text_and_excludes_attachments():
    from pmo_agents.email_sync.gmail_client import _extract_body
    def part(mime, text, **extra):
        return {'mimeType': mime, 'body': {'data': base64.urlsafe_b64encode(text.encode()).decode()}, **extra}
    payload = {'parts': [{'parts': [part('text/html', '<p>HTML copy</p>'), part('text/plain', 'Full source')]},
                         part('text/plain', 'Attachment', filename='private.txt')]}
    assert _extract_body(payload) == 'Full source'


def test_outlook_reads_full_body_and_all_pages(monkeypatch):
    from pmo_agents.email_sync.outlook_client import OutlookClient
    real_client = httpx.Client
    def handle(request):
        assert request.headers['prefer'] == 'outlook.body-content-type="text"'
        item = {'id': '2' if request.url.params.get('page') else '1', 'receivedDateTime': '2026-10-01T00:00:00Z',
                'bodyPreview': 'Short', 'body': {'contentType': 'html', 'content': '<p>Full evidence</p>'}}
        return httpx.Response(200, json={'value': [item], **({} if request.url.params.get('page') else
                      {'@odata.nextLink': 'https://graph.microsoft.com/v1.0/me/messages?page=2'})})
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs))
    rows = OutlookClient().list_recent_messages('test', None)
    assert [r.external_id for r in rows] == ['1', '2'] and all(r.body == 'Full evidence' for r in rows)


def test_gmail_pages_without_losing_earlier_mail(monkeypatch):
    from pmo_agents.email_sync.gmail_client import GmailClient
    real_client = httpx.Client
    def handle(request):
        if request.url.path.endswith('/messages'):
            if request.url.params.get('pageToken'):
                return httpx.Response(200, json={'messages': [{'id': 'older'}]})
            return httpx.Response(200, json={'messages': [{'id': 'newer'}], 'nextPageToken': 'page-2'})
        return httpx.Response(200, json={'id': request.url.path.rsplit('/', 1)[1], 'internalDate': '1790812800000', 'payload': {}})
    monkeypatch.setattr(httpx, 'Client', lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs))
    assert [m.external_id for m in GmailClient().list_recent_messages('test', None)] == ['newer', 'older']
