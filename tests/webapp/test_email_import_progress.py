import json

from pmo_agents.email_sync.base import EmailBatch
from pmo_agents.email_sync.errors import ExpiredEmailCursor
from pmo_agents.email_sync import tools
from pmo_agents.encryption import decrypt_text


def test_pending_import_shows_owner_recovery_and_restart_does_not_read_provider(
    client, pg_conn, org_id, test_user, fake_email_client, monkeypatch,
):
    cid = tools.create_connection(pg_conn, test_user['id'], 'google',
        dict(access_token='access', refresh_token='refresh', expires_in=3600), 'own@example.com')
    calls = []
    def batch(*args):
        calls.append(args)
        return EmailBatch([], {'cursor': 'private-provider-token'})
    monkeypatch.setattr(fake_email_client, 'list_messages_batch', batch, raising=False)
    response = client.post(f'/orgs/{org_id}/email/{cid}/sync-signal', follow_redirects=False)
    assert response.status_code == 303 and response.headers['location'] == f'/orgs/{org_id}/sources'
    page = client.get(f'/orgs/{org_id}/sources')
    assert 'Continue import' in page.text and 'Restart import' in page.text
    assert 'private-provider-token' not in page.text
    response = client.post(f'/orgs/{org_id}/email/{cid}/restart-signal', follow_redirects=False)
    assert response.status_code == 303 and len(calls) == 1
    state = pg_conn.execute('SELECT * FROM email_signal_sync_states WHERE org_id = %s AND connection_id = %s',
                            (org_id, cid)).fetchone()
    assert json.loads(decrypt_text(state['checkpoint']))['provider'] is None
    assert state['last_synced_at'] is None


def test_manual_failed_batch_keeps_rotated_refresh_token(
    client, pg_conn, org_id, test_user, fake_email_client, monkeypatch,
):
    cid = tools.create_connection(pg_conn, test_user['id'], 'google',
        dict(access_token='old', refresh_token='old-refresh', expires_in=-10), 'own@example.com')
    monkeypatch.setattr(fake_email_client, 'refresh_access_token', lambda token:
                        dict(access_token='new', refresh_token='rotated', expires_in=3600))
    def unavailable(*args):
        raise RuntimeError('Provider unavailable')
    monkeypatch.setattr(fake_email_client, 'list_messages_batch', unavailable, raising=False)
    response = client.post(f'/orgs/{org_id}/email/{cid}/sync-signal', follow_redirects=False)
    assert response.status_code == 303 and '?error=' in response.headers['location']
    connection = tools.fetch_connection(pg_conn, test_user['id'], cid)
    assert connection['refresh_token'] == 'rotated' and connection['access_token'] == 'new'
    assert connection['last_synced_at'] is None
    assert not pg_conn.execute('SELECT 1 FROM email_signal_sync_states WHERE connection_id = %s', (cid,)).fetchone()


def test_org_owner_cannot_restart_another_members_email_import(client, pg_conn, org_id):
    other = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('private@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org_id, other))
    cid = tools.create_connection(pg_conn, other, 'google',
        dict(access_token='access', refresh_token='refresh', expires_in=3600), 'private@example.com')
    response = client.post(f'/orgs/{org_id}/email/{cid}/restart-signal', follow_redirects=False)
    assert response.status_code == 404


def test_manual_gmail_history_expiration_schedules_replay_without_exposing_cursor(
    client, pg_conn, org_id, test_user, fake_email_client, monkeypatch,
):
    cid = tools.create_connection(pg_conn, test_user['id'], 'google',
        dict(access_token='access', refresh_token='refresh', expires_in=3600), 'own@example.com')
    calls = []
    def batch(token, since, checkpoint, completed_state):
        calls.append((checkpoint, completed_state))
        if completed_state is not None:
            raise ExpiredEmailCursor('Gmail history expired; full replay required')
        return EmailBatch([], completed_state={'history_id': '1234567890123456789'})
    monkeypatch.setattr(fake_email_client, 'list_changes_batch', batch, raising=False)
    response = client.post(f'/orgs/{org_id}/email/{cid}/sync-signal', follow_redirects=False)
    assert response.status_code == 303
    response = client.post(f'/orgs/{org_id}/email/{cid}/sync-signal', follow_redirects=False)
    assert response.status_code == 303 and response.headers['location'] == f'/orgs/{org_id}/sources'
    assert len(calls) == 2
    page = client.get(f'/orgs/{org_id}/sources')
    assert 'Continue import' in page.text and '1234567890123456789' not in page.text
    assert 'bootstrap' not in page.text and 'completed_provider_state' not in page.text
    saved = pg_conn.execute('SELECT * FROM email_signal_sync_states WHERE org_id = %s AND connection_id = %s',
                            (org_id, cid)).fetchone()
    assert json.loads(decrypt_text(saved['checkpoint']))['provider'] == {'kind': 'bootstrap'}
    assert saved['completed_provider_state'] is not None
