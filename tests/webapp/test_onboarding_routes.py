from webapp import queries as webapp_queries
from webapp.auth import hash_password


def test_role_questionnaire_form_renders_all_options(anon_client, pg_conn):
    webapp_queries.create_user(pg_conn, "dana@example.com", hash_password("pw"), [])
    anon_client.post("/login", data={"email": "dana@example.com", "password": "pw"}, follow_redirects=False)

    resp = anon_client.get("/onboarding/role?next=/orgs")
    assert resp.status_code == 200
    for label in ["CEO / Founder", "SVP / VP", "Portfolio Manager", "Project Manager", "Team Member", "Other"]:
        assert label in resp.text


def test_submitting_a_role_sets_it_and_redirects_to_next(anon_client, pg_conn):
    user = webapp_queries.create_user(pg_conn, "erin@example.com", hash_password("pw"), [])
    anon_client.post("/login", data={"email": "erin@example.com", "password": "pw"}, follow_redirects=False)

    resp = anon_client.post(
        "/onboarding/role", data={"role_category": "project_manager", "next": "/orgs"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/orgs"

    row = pg_conn.execute(
        "SELECT role_category FROM users WHERE id = %s", (user["user_id"],)
    ).fetchone()
    assert row["role_category"] == "project_manager"


def test_skip_for_now_sets_skipped_and_redirects(anon_client, pg_conn):
    user = webapp_queries.create_user(pg_conn, "frank@example.com", hash_password("pw"), [])
    anon_client.post("/login", data={"email": "frank@example.com", "password": "pw"}, follow_redirects=False)

    resp = anon_client.post(
        "/onboarding/role", data={"role_category": "skipped", "next": "/orgs"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == "/orgs"

    row = pg_conn.execute(
        "SELECT role_category FROM users WHERE id = %s", (user["user_id"],)
    ).fetchone()
    assert row["role_category"] == "skipped"

    # a second login no longer detours through onboarding
    login2 = anon_client.post("/login", data={"email": "frank@example.com", "password": "pw"}, follow_redirects=False)
    assert login2.headers["location"] == "/orgs"


def test_bogus_role_category_is_rejected_with_a_friendly_error(anon_client, pg_conn):
    webapp_queries.create_user(pg_conn, "gary@example.com", hash_password("pw"), [])
    anon_client.post("/login", data={"email": "gary@example.com", "password": "pw"}, follow_redirects=False)

    resp = anon_client.post(
        "/onboarding/role", data={"role_category": "not_a_real_role", "next": "/orgs"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/onboarding/role?error=")
