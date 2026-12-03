"""First healthcare security tranche: real sessions, content-free events, and cache policy."""
from datetime import datetime, timedelta, timezone
import json

import psycopg
import pytest

from pmo_agents.config import Settings, settings
from pmo_agents.security_events import record, recent_for_user
from webapp import queries
from webapp.auth import create_session, hash_password


def account(conn, email='security-fixture@example.com'):
    user = queries.create_user(conn, email, hash_password('long-fixture-password'), [])
    queries.set_user_role(conn, user['user_id'], 'skipped')
    return str(user['user_id'])


def sign_in(client, conn):
    uid = account(conn)
    result = client.post('/login', data={'email': 'security-fixture@example.com', 'password': 'long-fixture-password'})
    assert result.status_code == 303
    assert f'Max-Age={settings.session_absolute_hours * 3600}' in result.headers['set-cookie']
    return uid, result.cookies['session_token']


def test_session_has_configured_absolute_expiry_and_cookie(anon_client, pg_conn, monkeypatch):
    monkeypatch.setattr(settings, 'session_absolute_hours', 4)
    uid, token = sign_in(anon_client, pg_conn)
    row = pg_conn.execute(
        'SELECT token,created_at,expires_at,last_seen_at FROM sessions WHERE user_id=%s', (uid,)
    ).fetchone()
    assert row['token'] != token and len(row['token']) == 64
    remaining = row['expires_at'] - datetime.now(timezone.utc)
    assert timedelta(hours=3, minutes=59) < remaining <= timedelta(hours=4)
    assert row['last_seen_at'] is not None


def test_idle_session_is_rejected_and_not_revived(anon_client, pg_conn):
    uid, token = sign_in(anon_client, pg_conn)
    pg_conn.execute("UPDATE sessions SET last_seen_at=now()-interval '31 minutes' WHERE user_id=%s", (uid,))
    before = pg_conn.execute('SELECT last_seen_at FROM sessions WHERE user_id=%s', (uid,)).fetchone()['last_seen_at']
    response = anon_client.get('/account/security')
    assert response.status_code == 303 and response.headers['location'].startswith('/login')
    assert pg_conn.execute('SELECT last_seen_at FROM sessions WHERE user_id=%s', (uid,)).fetchone()['last_seen_at'] == before


def test_recent_activity_does_not_extend_absolute_session_lifetime(anon_client, pg_conn):
    uid, token = sign_in(anon_client, pg_conn)
    pg_conn.execute("UPDATE sessions SET created_at=now()-interval '9 hours',last_seen_at=now(),expires_at=now()+interval '1 day' WHERE user_id=%s", (uid,))
    response = anon_client.get('/account/security')
    assert response.status_code == 303 and response.headers['location'].startswith('/login')


def test_active_session_updates_activity_without_extending_expiry(anon_client, pg_conn):
    uid, token = sign_in(anon_client, pg_conn)
    pg_conn.execute("UPDATE sessions SET last_seen_at=now()-interval '10 minutes' WHERE user_id=%s", (uid,))
    before = pg_conn.execute('SELECT expires_at,last_seen_at FROM sessions WHERE user_id=%s', (uid,)).fetchone()
    response = anon_client.get('/account/security')
    assert response.status_code == 200
    after = pg_conn.execute('SELECT expires_at,last_seen_at FROM sessions WHERE user_id=%s', (uid,)).fetchone()
    assert after['last_seen_at'] > before['last_seen_at'] and after['expires_at'] == before['expires_at']


def test_legacy_expired_session_does_not_pass_new_idle_policy(anon_client, pg_conn):
    uid = account(pg_conn)
    token = create_session(pg_conn, uid)
    pg_conn.execute("UPDATE sessions SET expires_at=now()-interval '1 second' WHERE user_id=%s", (uid,))
    anon_client.cookies.set('session_token', token)
    assert anon_client.get('/account/security').status_code == 303


def test_login_and_logout_are_recorded_without_credentials(anon_client, pg_conn):
    uid, token = sign_in(anon_client, pg_conn)
    anon_client.post('/logout')
    rows = pg_conn.execute('SELECT * FROM security_events WHERE subject_user_id=%s ORDER BY id', (uid,)).fetchall()
    assert [r['event_type'] for r in rows] == ['sign_in_succeeded', 'session_revoked']
    payload = json.dumps(rows, default=str)
    assert 'security-fixture@example.com' not in payload and token not in payload and 'long-fixture-password' not in payload


def test_wrong_password_records_attempt_without_claiming_authenticated_actor(anon_client, pg_conn):
    uid = account(pg_conn)
    response = anon_client.post('/login', data={'email': 'security-fixture@example.com', 'password': 'wrong-secret'})
    assert response.status_code == 303 and 'session_token' not in response.cookies
    row = pg_conn.execute('SELECT * FROM security_events WHERE subject_user_id=%s', (uid,)).fetchone()
    assert row['event_type'] == 'sign_in_failed' and row['actor_user_id'] is None
    assert 'wrong-secret' not in json.dumps(row, default=str)


def test_security_history_is_personal_not_an_org_owner_view(anon_client, pg_conn):
    uid, _ = sign_in(anon_client, pg_conn)
    other = account(pg_conn, 'other-security@example.com')
    record(pg_conn, 'mfa_disabled', subject_user_id=other, actor_user_id=other)
    response = anon_client.get('/account/security?user_id=' + other)
    assert 'Signed in' in response.text and 'Recent account activity' in response.text
    assert 'Two-factor login turned off' not in response.text
    assert [r['label'] for r in recent_for_user(pg_conn, uid)] == ['Signed in']


@pytest.mark.parametrize('sql', ["UPDATE security_events SET event_type='mfa_disabled'", 'DELETE FROM security_events', 'TRUNCATE security_events'])
def test_audit_history_rejects_normal_mutation(pg_conn, member_id, sql):
    record(pg_conn, 'mfa_enabled', subject_user_id=member_id, actor_user_id=member_id)
    with pytest.raises(psycopg.errors.RaiseException, match='append-only'):
        with pg_conn.transaction():
            pg_conn.execute(sql)
    assert recent_for_user(pg_conn, member_id)[0]['label'] == 'Two-factor login turned on'


def test_security_change_and_audit_event_rollback_together(pg_conn, member_id):
    with pytest.raises(RuntimeError):
        with pg_conn.transaction():
            record(pg_conn, 'mfa_disabled', subject_user_id=member_id)
            raise RuntimeError('simulate change failure')
    assert recent_for_user(pg_conn, member_id) == []


def test_arbitrary_event_text_is_rejected(pg_conn):
    with pytest.raises(ValueError, match='unknown security event'):
        record(pg_conn, 'patient Jane Example diagnosis details')


@pytest.mark.parametrize('path', ['/login', '/forgot-password', '/reset-password?token=private-reset-fixture', '/account/security', '/missing-sensitive-resource'])
def test_dynamic_responses_are_not_cacheable(anon_client, path):
    response = anon_client.get(path)
    assert response.headers['cache-control'] == 'no-store, private'
    assert response.headers['pragma'] == 'no-cache'
    assert response.headers['surrogate-control'] == 'no-store'


def test_authenticated_page_and_bearer_error_are_not_cacheable(anon_client, pg_conn, monkeypatch):
    from contextlib import contextmanager
    from webapp import main
    @contextmanager
    def same_conn():
        yield pg_conn
    monkeypatch.setattr(main.mcp_http.provider, '_connect', same_conn)
    sign_in(anon_client, pg_conn)
    assert anon_client.get('/account/security').headers['cache-control'] == 'no-store, private'
    response = anon_client.post('/mcp', headers={'Authorization': 'Bearer invalid-test-token'}, json={'jsonrpc': '2.0', 'method': 'tools/list', 'id': 1})
    assert response.headers['cache-control'] == 'no-store, private'


def test_anonymous_static_assets_remain_cacheable(anon_client):
    response = anon_client.get('/static/help_voice.js')
    assert response.status_code == 200
    assert 'no-store' not in response.headers.get('cache-control', '')


@pytest.mark.parametrize('values', [{'session_idle_minutes': 0}, {'session_absolute_hours': 0}, {'session_absolute_hours': 25}])
def test_invalid_session_policy_is_rejected(values):
    with pytest.raises(ValueError):
        Settings(_env_file=None, **values)


def test_password_reset_bearer_is_not_stored_verbatim(pg_conn):
    from webapp.auth import create_password_reset_token
    uid = account(pg_conn, 'hashed-reset@example.com')
    token = create_password_reset_token(pg_conn, uid)
    row = pg_conn.execute(
        'SELECT token FROM password_reset_tokens WHERE user_id=%s', (uid,)
    ).fetchone()
    assert row is not None
    assert row['token'] != token
    assert len(row['token']) == 64


def test_privileged_mfa_policy_blocks_owner_admin_but_not_normal_project_work(
    client, pg_conn, org_id, test_user, monkeypatch,
):
    from webapp import two_factor

    monkeypatch.setattr(settings, 'require_privileged_mfa', True)

    # Ordinary organization/project work is not elevated administration.
    assert client.get(f'/orgs/{org_id}/projects').status_code == 200
    # Membership administration is Owner-gated and must fail closed until MFA is enrolled.
    blocked = client.get(f'/orgs/{org_id}/members')
    assert blocked.status_code == 403
    assert 'Two-factor login is required' in blocked.text

    secret = two_factor.start_setup(pg_conn, test_user['id'])
    codes = two_factor.confirm_setup(pg_conn, test_user['id'], two_factor.code_now(secret))
    assert codes
    assert client.get(f'/orgs/{org_id}/members').status_code == 200


def test_enabling_mfa_rotates_every_older_browser_session(
    client, pg_conn, test_user,
):
    from webapp import two_factor

    first = create_session(pg_conn, test_user['id'])
    second = create_session(pg_conn, test_user['id'])
    before = pg_conn.execute(
        'SELECT count(*) AS n FROM sessions WHERE user_id=%s', (test_user['id'],)
    ).fetchone()['n']
    assert before == 2

    secret = two_factor.start_setup(pg_conn, test_user['id'])
    response = client.post(
        '/account/security/confirm',
        data={'code': two_factor.code_now(secret)},
    )
    assert response.status_code == 200
    assert 'session_token' in response.cookies

    rows = pg_conn.execute(
        'SELECT token FROM sessions WHERE user_id=%s', (test_user['id'],)
    ).fetchall()
    assert len(rows) == 1
    # Neither pre-enrollment raw token can resolve after rotation.
    from webapp.auth import _token_digest
    assert rows[0]['token'] not in {_token_digest(first), _token_digest(second)}



def test_account_security_lists_sessions_without_exposing_bearer_or_hash(
    anon_client, pg_conn,
):
    from webapp.auth import _token_digest

    uid = account(pg_conn, 'session-list@example.com')
    current = create_session(pg_conn, uid)
    other = create_session(pg_conn, uid)
    anon_client.cookies.set('session_token', current)

    response = anon_client.get('/account/security')
    assert response.status_code == 200
    assert 'This browser' in response.text
    assert 'Other session' in response.text
    assert 'device fingerprint' in response.text
    assert current not in response.text
    assert other not in response.text
    assert _token_digest(current) not in response.text
    assert _token_digest(other) not in response.text


def test_user_can_revoke_one_other_session_without_ending_current_session(
    anon_client, pg_conn,
):
    from webapp.auth import _token_digest

    uid = account(pg_conn, 'session-revoke-one@example.com')
    current = create_session(pg_conn, uid)
    other = create_session(pg_conn, uid)
    other_id = pg_conn.execute(
        'SELECT id FROM sessions WHERE user_id=%s AND token=%s',
        (uid, _token_digest(other)),
    ).fetchone()['id']
    anon_client.cookies.set('session_token', current)

    response = anon_client.post(
        f'/account/security/sessions/{other_id}/revoke',
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers['location'].startswith('/account/security?message=')
    remaining = pg_conn.execute(
        'SELECT token FROM sessions WHERE user_id=%s ORDER BY created_at', (uid,)
    ).fetchall()
    assert [r['token'] for r in remaining] == [_token_digest(current)]

    event = pg_conn.execute(
        """SELECT event_type,affected_count FROM security_events
           WHERE subject_user_id=%s ORDER BY id DESC LIMIT 1""",
        (uid,),
    ).fetchone()
    assert event['event_type'] == 'sessions_revoked'
    assert event['affected_count'] == 1


def test_revoke_others_static_route_preserves_only_current_session(
    anon_client, pg_conn,
):
    from webapp.auth import _token_digest

    uid = account(pg_conn, 'session-revoke-others@example.com')
    current = create_session(pg_conn, uid)
    create_session(pg_conn, uid)
    create_session(pg_conn, uid)
    anon_client.cookies.set('session_token', current)

    response = anon_client.post(
        '/account/security/sessions/revoke-others',
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert 'Ended%202%20other%20sessions' in response.headers['location']
    rows = pg_conn.execute(
        'SELECT token FROM sessions WHERE user_id=%s', (uid,)
    ).fetchall()
    assert len(rows) == 1
    assert rows[0]['token'] == _token_digest(current)


def test_revoking_current_session_clears_browser_cookie_and_requires_login(
    anon_client, pg_conn,
):
    from webapp.auth import _token_digest

    uid = account(pg_conn, 'session-revoke-current@example.com')
    current = create_session(pg_conn, uid)
    current_id = pg_conn.execute(
        'SELECT id FROM sessions WHERE user_id=%s AND token=%s',
        (uid, _token_digest(current)),
    ).fetchone()['id']
    anon_client.cookies.set('session_token', current)

    response = anon_client.post(
        f'/account/security/sessions/{current_id}/revoke',
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers['location'].startswith('/login?message=')
    assert pg_conn.execute(
        'SELECT 1 FROM sessions WHERE user_id=%s', (uid,)
    ).fetchone() is None

    protected = anon_client.get('/account/security', follow_redirects=False)
    assert protected.status_code == 303
    assert protected.headers['location'].startswith('/login')



def test_resource_export_audit_is_typed_and_append_only(pg_conn, org_id, member_id):
    from pmo_agents.resource_audit import record_export

    record_export(
        pg_conn,
        org_id=org_id,
        actor_user_id=member_id,
        object_type='portfolio',
        object_id=org_id,
        action='export_pdf',
        destination='browser',
    )
    row = pg_conn.execute(
        'SELECT * FROM resource_access_events WHERE org_id=%s', (org_id,)
    ).fetchone()
    payload = json.dumps(dict(row), default=str)
    assert row['action'] == 'export_pdf'
    assert row['destination'] == 'browser'
    assert 'patient' not in payload.lower()

    with pytest.raises(ValueError, match='invalid audit destination'):
        record_export(
            pg_conn,
            org_id=org_id,
            actor_user_id=member_id,
            object_type='portfolio',
            object_id=org_id,
            action='export_pdf',
            destination='arbitrary-destination',
        )

    with pytest.raises(psycopg.errors.RaiseException, match='append-only'):
        with pg_conn.transaction():
            pg_conn.execute(
                "UPDATE resource_access_events SET destination='google' WHERE org_id=%s",
                (org_id,),
            )


def test_required_mfa_sends_everyone_to_setup_then_back(client, pg_conn, org_id, test_user, monkeypatch):
    from webapp import two_factor

    monkeypatch.setattr(settings, 'require_mfa', True)

    page = f'/orgs/{org_id}/projects'
    blocked = client.get(page, follow_redirects=False)
    assert blocked.status_code == 303
    assert blocked.headers['location'] == f'/account/security?next={page}'

    setup = client.get(f'/account/security?next={page}')
    assert setup.status_code == 200
    assert 'Two-factor login is required for your account' in setup.text
    assert f'name="next" value="{page}"' in setup.text

    secret = two_factor.start_setup(pg_conn, test_user['id'])
    done = client.post(
        '/account/security/confirm', data={'code': two_factor.code_now(secret), 'next': page},
    )
    assert done.status_code == 200
    assert f'href="{page}"' in done.text  # "I've saved them, continue" goes back where they were
    assert client.get(page).status_code == 200


def test_required_mfa_cannot_be_turned_off(client, pg_conn, test_user, monkeypatch):
    from webapp import two_factor

    secret = two_factor.start_setup(pg_conn, test_user['id'])
    assert two_factor.confirm_setup(pg_conn, test_user['id'], two_factor.code_now(secret))
    monkeypatch.setattr(settings, 'require_mfa', True)

    assert 'Turn off two-factor login' not in client.get('/account/security').text
    response = client.post(
        '/account/security/disable',
        data={'password': 'irrelevant', 'code': two_factor.code_now(secret)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert two_factor.is_enabled(pg_conn, test_user['id'])


def test_mfa_exemption_covers_only_a_named_account_with_no_authority(client, pg_conn, org_id, test_user, monkeypatch):
    from webapp import two_factor

    monkeypatch.setattr(settings, 'require_mfa', True)
    page = f'/orgs/{org_id}/projects'

    # Not named: still sent to setup.
    monkeypatch.setattr(settings, 'mfa_exempt_emails', 'someone-else@example.com')
    assert client.get(page, follow_redirects=False).status_code == 303

    # Named, but an Owner: the exemption does not apply.
    monkeypatch.setattr(settings, 'mfa_exempt_emails', f" Someone-Else@example.com, {test_user['email'].upper()} ")
    blocked = client.get(page, follow_redirects=False)
    assert blocked.status_code == 303 and blocked.headers['location'].startswith('/account/security')

    # Named and an Admin: still not exempt.
    pg_conn.execute("UPDATE user_orgs SET is_owner = false, is_admin = true WHERE user_id = %s", (test_user['id'],))
    assert client.get(page, follow_redirects=False).status_code == 303

    # Named, an ordinary member: allowed in without two-factor login, and not told it is required.
    pg_conn.execute("UPDATE user_orgs SET is_admin = false WHERE user_id = %s", (test_user['id'],))
    assert client.get(page, follow_redirects=False).status_code == 200
    assert 'Two-factor login is required for your account' not in client.get('/account/security').text

    # An exempt account that did turn it on may turn it off again; the route no longer refuses outright.
    secret = two_factor.start_setup(pg_conn, test_user['id'])
    assert two_factor.confirm_setup(pg_conn, test_user['id'], two_factor.code_now(secret))
    assert 'Turn off two-factor login' in client.get('/account/security').text

    # An operator is never exempt (checked directly: the test client injects a fixed user record).
    from webapp.auth import mfa_required_for
    assert not mfa_required_for(pg_conn, {**test_user, 'is_operator': False})
    assert mfa_required_for(pg_conn, {**test_user, 'is_operator': True})


def test_required_mfa_is_only_recommended_for_lite_only_accounts(client, pg_conn, org_id, test_user, monkeypatch):
    from webapp.auth import mfa_required_for

    monkeypatch.setattr(settings, 'require_mfa', True)
    user = {'id': test_user['id'], 'email': test_user['email'], 'is_operator': False}
    assert mfa_required_for(pg_conn, user)

    # Every organization on Lite: optional, and the security page recommends it with how-to help.
    pg_conn.execute("INSERT INTO org_account_plans (org_id, plan) VALUES (%s, 'free_individual')", (org_id,))
    assert not mfa_required_for(pg_conn, user)
    page = client.get('/account/security').text
    assert 'Two-factor login is required for your account' not in page
    assert 'Recommended, not required.' in page
    assert 'How to set it up' in page

    # Operators must still use it.
    assert mfa_required_for(pg_conn, {**user, 'is_operator': True})

    # Joining a team organization makes it required again.
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Team org') RETURNING id").fetchone()['id'])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (test_user['id'], other))
    pg_conn.execute("INSERT INTO org_account_plans (org_id, plan) VALUES (%s, 'team')", (other,))
    assert mfa_required_for(pg_conn, user)


def test_setup_ignores_an_offsite_next(client, monkeypatch):
    monkeypatch.setattr(settings, 'require_mfa', True)
    page = client.get('/account/security?next=//evil.example/x')
    assert 'evil.example' not in page.text


def test_setup_page_shows_a_scannable_qr_code(client, pg_conn, test_user):
    from webapp import two_factor

    two_factor.start_setup(pg_conn, test_user['id'])
    page = client.get('/account/security').text
    assert '<svg' in page and 'QR code for setting up two-factor login' in page
    assert 'Tap here to add Ondatrace' in page and "Can't scan it?" in page
