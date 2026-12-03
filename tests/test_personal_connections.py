"""personal_connections: the token lifecycle every personal connection shares, checked once against
each kind (email, calendar, documents, meeting platforms)."""

from datetime import datetime, timedelta, timezone

import pytest

from pmo_agents import personal_connections as pc
from pmo_agents.calendar_sync import tools as calendar
from pmo_agents.docs_export import tools as docs
from pmo_agents.email_sync import tools as email
from pmo_agents.meeting_platforms import tools as meetings

KINDS = {
    "email": (email.create_connection, "google", lambda: email._store("google")),
    "calendar": (calendar.create_connection, "google", lambda: calendar._STORE),
    "docs": (docs.create_connection, "google", lambda: docs._STORE),
    "meetings": (meetings.create_connection, "zoom", lambda: meetings._STORE),
}


def _user(conn):
    return str(conn.execute("INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id",
                            (f"u{datetime.now().timestamp()}@x.com",)).fetchone()["id"])


def _row(conn, store, connection_id):
    return pc.decrypt_row(dict(conn.execute(f"SELECT * FROM {store.table} WHERE id = %s", (connection_id,)).fetchone()))


class Refresh:
    def __init__(self, data=None, fail=False):
        self.calls, self.data, self.fail = [], data or {"access_token": "new", "expires_in": 3600}, fail

    def __call__(self, refresh_token):
        self.calls.append(refresh_token)
        if self.fail:
            raise RuntimeError("provider said no: secret-detail")
        return self.data


@pytest.mark.parametrize("kind", KINDS)
def test_reconnecting_keeps_the_refresh_token_when_none_is_sent(pg_conn, kind):
    create, provider, store = KINDS[kind]
    user = _user(pg_conn)
    cid = create(pg_conn, user, provider, {"access_token": "a", "refresh_token": "r1", "expires_in": 3600}, "me@x.com")
    create(pg_conn, user, provider, {"access_token": "b", "expires_in": 3600}, "me@x.com")
    row = _row(pg_conn, store(), cid)
    assert (row["access_token"], row["refresh_token"]) == ("b", "r1")


@pytest.mark.parametrize("kind", KINDS)
def test_a_rotated_refresh_token_is_kept_and_failures_say_reconnect(pg_conn, kind):
    create, provider, store = KINDS[kind]
    user = _user(pg_conn)
    cid = create(pg_conn, user, provider, {"access_token": "a", "refresh_token": "r1", "expires_in": -10}, "me@x.com")
    connection = _row(pg_conn, store(), cid)
    refresh = Refresh({"access_token": "fresh", "refresh_token": "r2", "expires_in": 3600})
    assert pc.valid_access_token(pg_conn, store(), connection, refresh) == "fresh"
    assert _row(pg_conn, store(), cid)["refresh_token"] == "r2"

    pg_conn.execute(f"UPDATE {store().table} SET token_expires_at = now() - interval '1 hour' WHERE id = %s", (cid,))
    connection = _row(pg_conn, store(), cid)
    with pytest.raises(store().auth_error) as caught:
        pc.valid_access_token(pg_conn, store(), connection, Refresh(fail=True))
    assert "secret-detail" not in str(caught.value)


def test_a_token_another_job_just_refreshed_is_used_not_refreshed_again(pg_conn):
    store = docs._STORE
    user = _user(pg_conn)
    cid = docs.create_connection(pg_conn, user, "google", {"access_token": "a", "refresh_token": "r1", "expires_in": -10},
                                 "me@x.com")
    stale = _row(pg_conn, store, cid)
    # Meanwhile another job renewed it.
    pg_conn.execute(f"UPDATE {store.table} SET access_token = %s, token_expires_at = %s WHERE id = %s",
                    (pc.encrypt_text("theirs"), datetime.now(timezone.utc) + timedelta(hours=1), cid))
    refresh = Refresh()
    assert pc.valid_access_token(pg_conn, store, stale, refresh) == "theirs" and refresh.calls == []


def test_signing_in_as_another_account_runs_the_store_reset(pg_conn):
    seen = []
    store = pc.Store("user_docs_connections", docs.DocsAuthError, lambda conn, cid: seen.append(cid))
    user = _user(pg_conn)
    cid = pc.save(pg_conn, store, user, "google", {"access_token": "a"}, "me@x.com")
    pc.save(pg_conn, store, user, "google", {"access_token": "b"}, "ME@x.com ")
    assert seen == []
    pc.save(pg_conn, store, user, "google", {"access_token": "c"}, "someone-else@x.com")
    pc.save(pg_conn, store, user, "google", {"access_token": "d"}, None)
    assert seen == [cid, cid]
