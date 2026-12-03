from datetime import datetime, timezone
import json

import pytest

from pmo_agents.connectors.base import ExternalComm, SignalBatch
from pmo_agents.connectors.registry import CONNECTOR_FACTORIES
from pmo_agents.connectors.signal_sync import restart_native_import, sync_native_signals
from pmo_agents.connectors.tools import create_org_connector
from pmo_agents.encryption import decrypt_text


def connect(conn, org, owner, provider):
    return create_org_connector(conn, org, None, provider, 'signal',
        config=dict(owner_user_id=owner, team_id='team', channel_id='channel',
                    instance_url='https://example.my.salesforce.com', api_version='v60.0'),
        credentials={'access_token': 'private-access-token'})


@pytest.mark.parametrize('provider', ['teams_signal', 'salesforce_signal', 'smartsheet_signal'])
def test_owners_pending_native_scan_can_restart_and_continue_without_losing_evidence(
    client, pg_conn, org_id, test_user, monkeypatch, provider,
):
    calls = []
    class Fake:
        def __init__(self, config, credentials): pass
        def pull_comms_batch(self, since, checkpoint):
            calls.append((since, checkpoint))
            ids = ['one', 'two'] if not checkpoint else ['two', 'three']
            return SignalBatch([ExternalComm(mid, 'Sender', mid, datetime(2026, 10, 1, tzinfo=timezone.utc)) for mid in ids],
                               {'cursor': 'private-page-token'} if not checkpoint else None)
    monkeypatch.setitem(CONNECTOR_FACTORIES, provider, Fake)
    cid = connect(pg_conn, org_id, test_user['id'], provider)
    assert not sync_native_signals(pg_conn, org_id, cid)['sync_complete']
    page = client.get(f'/orgs/{org_id}/sources')
    assert page.status_code == 200
    assert f'/sources/connectors/{cid}/restart' in page.text and f'/sources/connectors/{cid}/continue' in page.text
    assert 'private-page-token' not in page.text and 'private-access-token' not in page.text
    pg_conn.execute("UPDATE org_connectors SET signal_sync_checkpoint = 'invalid' WHERE id = %s", (cid,))
    response = client.post(f'/orgs/{org_id}/sources/connectors/{cid}/restart', follow_redirects=False)
    assert response.status_code == 303 and len(calls) == 1
    row = pg_conn.execute('SELECT * FROM org_connectors WHERE id = %s', (cid,)).fetchone()
    restarted = json.loads(decrypt_text(row['signal_sync_checkpoint']))
    assert row['last_synced_at'] is None and restarted['provider'] == {}
    response = client.post(f'/orgs/{org_id}/sources/connectors/{cid}/continue', follow_redirects=False)
    assert response.status_code == 303 and response.headers['location'] == f'/orgs/{org_id}/sources'
    assert calls[-1] == (None, {})
    response = client.post(f'/orgs/{org_id}/sources/connectors/{cid}/continue', follow_redirects=False)
    assert response.status_code == 303 and response.headers['location'] == f'/orgs/{org_id}/today'
    row = pg_conn.execute('SELECT * FROM org_connectors WHERE id = %s', (cid,)).fetchone()
    assert row['signal_sync_checkpoint'] is None and row['last_synced_at'] == datetime.fromisoformat(restarted['started_at'])
    messages = pg_conn.execute('SELECT is_personal, owner_user_id FROM inbox_messages WHERE external_source = %s', (cid,)).fetchall()
    assert len(messages) == 3 and all(m['is_personal'] and str(m['owner_user_id']) == test_user['id'] for m in messages)
    # Stale UI submissions cannot start another scan, even after the worker completes it.
    for action in ('restart', 'continue'):
        assert client.post(f'/orgs/{org_id}/sources/connectors/{cid}/{action}', follow_redirects=False).status_code == 303
    assert len(calls) == 3


@pytest.mark.parametrize('action', ['restart', 'continue'])
@pytest.mark.parametrize('provider', ['teams_signal', 'smartsheet_signal'])
def test_org_owner_cannot_control_another_members_native_source(client, pg_conn, org_id, monkeypatch, action, provider):
    other = str(pg_conn.execute("INSERT INTO users (email, password_hash) VALUES ('personal@example.com', 'x') RETURNING id").fetchone()['id'])
    pg_conn.execute('INSERT INTO user_orgs (org_id, user_id) VALUES (%s, %s)', (org_id, other))
    cid = connect(pg_conn, org_id, other, provider)
    pg_conn.execute("UPDATE org_connectors SET signal_sync_checkpoint = 'invalid' WHERE id = %s", (cid,))
    monkeypatch.setitem(CONNECTOR_FACTORIES, provider, lambda *a: pytest.fail('nonowner provider access'))
    page = client.get(f'/orgs/{org_id}/sources')
    assert f'/sources/connectors/{cid}' not in page.text
    response = client.post(f'/orgs/{org_id}/sources/connectors/{cid}/{action}', follow_redirects=False)
    assert response.status_code == 404
    assert pg_conn.execute('SELECT signal_sync_checkpoint FROM org_connectors WHERE id = %s', (cid,)).fetchone()['signal_sync_checkpoint'] == 'invalid'


def test_failed_native_continue_keeps_progress_and_provider_detail_out_of_the_page(
    client, pg_conn, org_id, test_user, monkeypatch,
):
    fail = [False]
    class Fake:
        def __init__(self, config, credentials): pass
        def pull_comms_batch(self, since, checkpoint):
            if fail[0]:
                raise RuntimeError('https://provider.example?token=secret-cursor body=personal-evidence')
            return SignalBatch([], {'cursor': 'private-page-token'})
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'salesforce_signal', Fake)
    cid = connect(pg_conn, org_id, test_user['id'], 'salesforce_signal')
    sync_native_signals(pg_conn, org_id, cid)
    saved = pg_conn.execute('SELECT * FROM org_connectors WHERE id = %s', (cid,)).fetchone()
    fail[0] = True
    response = client.post(f'/orgs/{org_id}/sources/connectors/{cid}/continue', follow_redirects=False)
    assert response.status_code == 303 and '?error=' in response.headers['location']
    assert 'secret-cursor' not in response.headers['location'] and 'personal-evidence' not in response.headers['location']
    assert pg_conn.execute('SELECT * FROM org_connectors WHERE id = %s', (cid,)).fetchone() == saved


@pytest.mark.parametrize('action', ['restart', 'continue'])
def test_native_recovery_forms_require_the_existing_csrf_token(client, pg_conn, org_id, test_user, monkeypatch, action):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, 'csrf_protection_enabled', True)
    monkeypatch.setattr(settings, 'app_env', 'local')
    calls = []
    class Fake:
        def __init__(self, config, credentials): pass
        def pull_comms_batch(self, since, checkpoint):
            calls.append(checkpoint)
            return SignalBatch([])
    monkeypatch.setitem(CONNECTOR_FACTORIES, 'salesforce_signal', Fake)
    cid = connect(pg_conn, org_id, test_user['id'], 'salesforce_signal')
    pg_conn.execute("UPDATE org_connectors SET signal_sync_checkpoint = 'invalid' WHERE id = %s", (cid,))
    restart_native_import(pg_conn, org_id, cid, actor_user_id=test_user['id'])
    before = pg_conn.execute('SELECT * FROM org_connectors WHERE id = %s', (cid,)).fetchone()
    page = client.get(f'/orgs/{org_id}/sources')
    token = client.cookies.get('csrf_token')
    assert token and 'name="csrf_token"' in page.text
    url = f'/orgs/{org_id}/sources/connectors/{cid}/{action}'
    assert client.post(url, follow_redirects=False).status_code == 403
    assert calls == [] and pg_conn.execute('SELECT * FROM org_connectors WHERE id = %s', (cid,)).fetchone() == before
    assert client.post(url, data={'csrf_token': token}, follow_redirects=False).status_code == 303
