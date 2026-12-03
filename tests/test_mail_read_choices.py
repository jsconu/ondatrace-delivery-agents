"""Mail a person chose not to have read (Your accounts -> What Ondatrace reads) never becomes evidence."""

from datetime import datetime, timezone

import httpx

from pmo_agents import workspace_accounts
from pmo_agents.email_sync import tools
from pmo_agents.email_sync.base import EmailMessage
from pmo_agents.email_sync.gmail_client import _parse_message
from pmo_agents.email_sync.outlook_client import _labels
from tests.fixtures.email_sync_fixtures import FakeEmailClient

WHEN = datetime(2026, 10, 1, tzinfo=timezone.utc)
TOKENS = dict(access_token='access', refresh_token='refresh', expires_in=3600)


def _message(mid, *labels):
    return EmailMessage(mid, f'Subject {mid}', 'sender@example.com', 'body', WHEN, labels=labels)


def test_a_new_gmail_connection_skips_promotions_social_and_forums_until_its_owner_chooses(pg_conn, member_id):
    tools.create_connection(pg_conn, member_id, 'google', TOKENS, 'one@example.com')
    tools.create_connection(pg_conn, member_id, 'microsoft', TOKENS, 'one@example.com')
    google = tools.read_choices(pg_conn, member_id, 'google')
    assert [e['id'] for e in google['skip']] == ['CATEGORY_PROMOTIONS', 'CATEGORY_SOCIAL', 'CATEGORY_FORUMS']
    assert google['confirmed'] is False
    assert tools.read_choices(pg_conn, member_id, 'microsoft')['skip'] == []


def test_reconnecting_keeps_what_the_person_chose(pg_conn, member_id):
    tools.create_connection(pg_conn, member_id, 'google', TOKENS, 'one@example.com')
    tools.save_read_choices(pg_conn, member_id, 'google', [{'id': 'Label_7', 'name': 'Family'}])
    tools.create_connection(pg_conn, member_id, 'google', TOKENS, 'one@example.com')
    choices = tools.read_choices(pg_conn, member_id, 'google')
    assert choices['skip'] == [{'id': 'Label_7', 'name': 'Family'}] and choices['confirmed']


def test_skipped_mail_is_never_pulled_in(pg_conn, org_id, member_id):
    cid = tools.create_connection(pg_conn, member_id, 'google', TOKENS, 'one@example.com')
    client = FakeEmailClient()
    client.scripted_messages = [_message('work', 'INBOX', 'CATEGORY_UPDATES'),
                                _message('sale', 'INBOX', 'CATEGORY_PROMOTIONS'), _message('sent', 'SENT')]
    result = tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)
    assert result['pulled'] == 2 and result['skipped_by_choice'] == 1
    bodies = [r['body'] for r in pg_conn.execute(
        'SELECT body FROM inbox_messages WHERE org_id = %s', (org_id,)).fetchall()]
    assert not any('Subject sale' in b for b in bodies)


def test_choosing_to_read_everything_reads_everything(pg_conn, org_id, member_id):
    cid = tools.create_connection(pg_conn, member_id, 'google', TOKENS, 'one@example.com')
    tools.save_read_choices(pg_conn, member_id, 'google', [])
    client = FakeEmailClient()
    client.scripted_messages = [_message('sale', 'INBOX', 'CATEGORY_PROMOTIONS')]
    assert tools.pull_emails_as_signal(pg_conn, org_id, member_id, cid, client)['pulled'] == 1


def test_providers_report_what_a_message_is_labelled():
    gmail = _parse_message({'id': 'm1', 'internalDate': '0', 'labelIds': ['INBOX', 'CATEGORY_SOCIAL'],
                            'payload': {'headers': [], 'body': {}}})
    assert gmail.labels == ('INBOX', 'CATEGORY_SOCIAL')
    assert _labels({'inferenceClassification': 'other'}) == ('other',)
    assert _labels({}) == ()


def test_gmail_offers_its_tabs_and_the_persons_own_labels_and_still_the_tabs_if_listing_fails():
    def labels(request):
        return httpx.Response(200, json={'labels': [
            {'id': 'INBOX', 'name': 'INBOX', 'type': 'system'},
            {'id': 'Label_2', 'name': 'receipts', 'type': 'user'},
            {'id': 'Label_1', 'name': 'Acme launch', 'type': 'user'}]})
    options = workspace_accounts.WorkspaceAccounts(httpx.MockTransport(labels)).list_mail_labels('google', 'token')
    assert [o['name'] for o in options] == ['Promotions', 'Social', 'Updates', 'Forums', 'Acme launch', 'receipts']
    broken = workspace_accounts.WorkspaceAccounts(httpx.MockTransport(lambda r: httpx.Response(403)))
    assert [o['kind'] for o in broken.list_mail_labels('google', 'token')] == ['tab'] * 4
    assert workspace_accounts.WorkspaceAccounts().list_mail_labels('microsoft', '') == [
        {'id': 'other', 'name': 'Other', 'kind': 'tab'}]
