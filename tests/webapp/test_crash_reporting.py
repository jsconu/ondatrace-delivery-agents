"""Tests for Sentry crash reporting (webapp/main.py's sentry_sdk.init call, webapp/auth.py's
sentry_sdk.set_user call). No live Sentry project/DSN is used anywhere here -- SENTRY_DSN is
unset in this test process (same as every other optional-integration key), so sentry_sdk.init()
is exercised in its own documented no-op mode: a real Client object exists, but with no transport,
so nothing is ever actually sent anywhere. That's the behavior worth locking down here, plus the
one piece of app-specific wiring (clearing account identity from external crash reports) that isn't
just "call the vendor SDK and trust it."
"""

import sentry_sdk

from webapp import queries as webapp_queries
from webapp.auth import hash_password
from webapp.terms import TERMS_VERSION


def test_sentry_is_a_real_noop_with_no_dsn_configured():
    """webapp/main.py already ran sentry_sdk.init(dsn=settings.sentry_dsn, ...) at import time,
    with settings.sentry_dsn unset in this test process -- confirms that leaves the SDK with no
    transport (nothing capture_exception could possibly deliver anywhere), not just "configured
    but pointed at a fake endpoint"."""
    client = sentry_sdk.get_client()
    assert client.dsn is None
    assert client.transport is None

    try:
        raise ValueError("a real exception, capture_exception should still no-op cleanly")
    except ValueError:
        event_id = sentry_sdk.capture_exception()
    assert event_id is None


def _real_logged_in_user(pg_conn, anon_client, email="crashy@example.com"):
    user = webapp_queries.create_user(pg_conn, email, hash_password("correcthorse"), [])
    webapp_queries.set_user_role(pg_conn, user["user_id"], "skipped")
    pg_conn.execute(
        "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)",
        (user["user_id"], TERMS_VERSION),
    )
    resp = anon_client.post("/login", data={"email": email, "password": "correcthorse"})
    assert resp.status_code == 303
    return user["user_id"], email


def test_get_current_user_clears_identity_from_sentry(anon_client, pg_conn, monkeypatch):
    """Authenticated requests clear account identity before external reporting."""
    calls = []
    monkeypatch.setattr("webapp.auth.sentry_sdk.set_user", lambda value: calls.append(value))

    user_id, email = _real_logged_in_user(pg_conn, anon_client)
    resp = anon_client.get("/orgs")
    assert resp.status_code == 200

    assert calls == [None]


def test_an_unauthenticated_request_never_calls_set_user(anon_client, monkeypatch):
    calls = []
    monkeypatch.setattr("webapp.auth.sentry_sdk.set_user", lambda value: calls.append(value))

    anon_client.get("/login")
    assert calls == []

