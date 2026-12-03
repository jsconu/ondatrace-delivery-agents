"""Tests for the page-view tracking middleware (webapp/main.py::_track_page_view). This is the
one thing in the app that can't be exercised through the standard `client` fixture's dependency
overrides -- the middleware reads a real session cookie, which that fixture never sets (auth is
bypassed at the dependency level instead). anon_client's own real /login flow is what gives a
TestClient an actual cookie to carry into a follow-up GET, exercising the middleware for real.
"""

from webapp import queries as webapp_queries
from webapp.auth import hash_password
from webapp.terms import TERMS_VERSION


def _real_logged_in_user(pg_conn, anon_client, email="tracked@example.com"):
    user = webapp_queries.create_user(pg_conn, email, hash_password("correcthorse"), [])
    webapp_queries.set_user_role(pg_conn, user["user_id"], "skipped")
    pg_conn.execute(
        "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)",
        (user["user_id"], TERMS_VERSION),
    )
    resp = anon_client.post("/login", data={"email": email, "password": "correcthorse"})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/orgs"
    return user["user_id"]


def test_a_real_get_request_records_a_page_view(anon_client, pg_conn):
    user_id = _real_logged_in_user(pg_conn, anon_client)
    resp = anon_client.get("/orgs")
    assert resp.status_code == 200

    row = pg_conn.execute(
        "SELECT path FROM page_views WHERE user_id = %s", (user_id,)
    ).fetchone()
    assert row is not None
    assert row["path"] == "/orgs"


def test_opted_out_user_gets_no_page_view_recorded(anon_client, pg_conn):
    user_id = _real_logged_in_user(pg_conn, anon_client, email="optedout@example.com")
    pg_conn.execute("UPDATE users SET analytics_opt_out = true WHERE id = %s", (user_id,))

    anon_client.get("/orgs")
    count = pg_conn.execute(
        "SELECT count(*) AS c FROM page_views WHERE user_id = %s", (user_id,)
    ).fetchone()["c"]
    assert count == 0


def test_an_unauthenticated_request_records_nothing(anon_client, pg_conn):
    before = pg_conn.execute("SELECT count(*) AS c FROM page_views").fetchone()["c"]
    anon_client.get("/login")
    after = pg_conn.execute("SELECT count(*) AS c FROM page_views").fetchone()["c"]
    assert after == before


def test_static_assets_are_never_tracked(anon_client, pg_conn):
    user_id = _real_logged_in_user(pg_conn, anon_client, email="static@example.com")
    anon_client.get("/static/style.css")
    count = pg_conn.execute(
        "SELECT count(*) AS c FROM page_views WHERE user_id = %s AND path LIKE '/static/%%'",
        (user_id,),
    ).fetchone()["c"]
    assert count == 0
