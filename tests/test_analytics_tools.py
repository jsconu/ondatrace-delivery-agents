import hashlib

from pmo_agents.analytics.tools import (
    fetch_billing_summary,
    fetch_demographics_summary,
    fetch_usage_summary,
    org_id_from_path,
    record_page_view,
    resolve_user_id,
    set_analytics_opt_out,
)
from tests.fixtures.gamification_fixtures import seed_user


def test_org_id_from_path():
    assert org_id_from_path("/orgs/abc-123/projects") == "abc-123"
    assert org_id_from_path("/orgs/abc-123") == "abc-123"
    assert org_id_from_path("/help") is None
    assert org_id_from_path("/login") is None


def test_resolve_user_id_from_a_real_session(pg_conn):
    user_id = seed_user(pg_conn)
    raw_token = "tok-123"
    pg_conn.execute(
        "INSERT INTO sessions (token, user_id, expires_at) "
        "VALUES (%s, %s, now() + interval '1 day')",
        (hashlib.sha256(raw_token.encode("utf-8")).hexdigest(), user_id),
    )
    assert resolve_user_id(pg_conn, raw_token) == str(user_id)


def test_resolve_user_id_returns_none_for_an_unknown_or_expired_token(pg_conn):
    user_id = seed_user(pg_conn)
    raw_token = "expired-tok"
    pg_conn.execute(
        "INSERT INTO sessions (token, user_id, expires_at) "
        "VALUES (%s, %s, now() - interval '1 day')",
        (hashlib.sha256(raw_token.encode("utf-8")).hexdigest(), user_id),
    )
    assert resolve_user_id(pg_conn, raw_token) is None
    assert resolve_user_id(pg_conn, "never-existed") is None


def test_record_page_view_inserts_a_row(pg_conn):
    user_id = seed_user(pg_conn)
    record_page_view(pg_conn, user_id, "/orgs/abc/today")
    row = pg_conn.execute(
        "SELECT path, org_id, duration_seconds FROM page_views WHERE user_id = %s", (user_id,)
    ).fetchone()
    assert row["path"] == "/orgs/abc/today"
    assert row["org_id"] == "abc"
    assert row["duration_seconds"] is None


def test_record_page_view_closes_out_the_prior_open_view(pg_conn):
    user_id = seed_user(pg_conn)
    record_page_view(pg_conn, user_id, "/orgs/abc/today")
    record_page_view(pg_conn, user_id, "/orgs/abc/projects")

    rows = pg_conn.execute(
        "SELECT path, duration_seconds FROM page_views WHERE user_id = %s ORDER BY viewed_at", (user_id,)
    ).fetchall()
    assert len(rows) == 2
    assert rows[0]["path"] == "/orgs/abc/today"
    assert rows[0]["duration_seconds"] is not None  # closed out by the second view
    assert rows[1]["path"] == "/orgs/abc/projects"
    assert rows[1]["duration_seconds"] is None  # still open


def test_record_page_view_is_a_no_op_when_opted_out(pg_conn):
    user_id = seed_user(pg_conn)
    set_analytics_opt_out(pg_conn, user_id, True)
    record_page_view(pg_conn, user_id, "/orgs/abc/today")
    count = pg_conn.execute(
        "SELECT count(*) AS c FROM page_views WHERE user_id = %s", (user_id,)
    ).fetchone()["c"]
    assert count == 0


def test_set_analytics_opt_out_round_trips(pg_conn):
    user_id = seed_user(pg_conn)
    assert pg_conn.execute(
        "SELECT analytics_opt_out FROM users WHERE id = %s", (user_id,)
    ).fetchone()["analytics_opt_out"] is False

    set_analytics_opt_out(pg_conn, user_id, True)
    assert pg_conn.execute(
        "SELECT analytics_opt_out FROM users WHERE id = %s", (user_id,)
    ).fetchone()["analytics_opt_out"] is True


def test_fetch_usage_summary(pg_conn):
    user_id = seed_user(pg_conn)
    record_page_view(pg_conn, user_id, "/orgs/abc/today")
    record_page_view(pg_conn, user_id, "/orgs/abc/today")
    record_page_view(pg_conn, user_id, "/orgs/abc/projects")

    summary = fetch_usage_summary(pg_conn, days=30)
    assert summary["total_views"] == 3
    assert summary["active_users"] == 1
    top = {p["path"]: p["views"] for p in summary["top_pages"]}
    assert top["/orgs/abc/today"] == 2
    assert top["/orgs/abc/projects"] == 1


def test_fetch_usage_summary_excludes_views_outside_the_window(pg_conn):
    user_id = seed_user(pg_conn)
    pg_conn.execute(
        "INSERT INTO page_views (user_id, path, viewed_at) VALUES (%s, '/old', now() - interval '60 days')",
        (user_id,),
    )
    summary = fetch_usage_summary(pg_conn, days=30)
    assert summary["total_views"] == 0


def test_fetch_demographics_summary_counts_opt_outs_and_roles(pg_conn, org_id):
    from tests.fixtures.gamification_fixtures import seed_user as _seed

    u1 = _seed(pg_conn, email="demographics1@example.com")
    u2 = _seed(pg_conn, email="demographics2@example.com")
    pg_conn.execute("UPDATE users SET role_category = 'project_manager' WHERE id = %s", (u1,))
    set_analytics_opt_out(pg_conn, u2, True)

    summary = fetch_demographics_summary(pg_conn)
    assert summary["total_users"] >= 2
    assert summary["opted_out"] >= 1
    roles = {r["role_category"]: r["user_count"] for r in summary["roles"]}
    assert roles.get("project_manager", 0) >= 1


def test_fetch_billing_summary_reflects_real_entitlements(pg_conn, org_id):
    from pmo_agents.entitlements import grant_entitlement

    grant_entitlement(pg_conn, org_id, "status")
    rows = fetch_billing_summary(pg_conn)
    row = next(r for r in rows if str(r["id"]) == org_id)
    assert row["active_agent_count"] >= 1
    assert row["has_billing"] is False  # this org has no stripe_customer_id in tests
