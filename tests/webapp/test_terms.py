from urllib.parse import quote

from webapp import queries as webapp_queries
from webapp.auth import hash_password


def _login(anon_client, email, password):
    resp = anon_client.post("/login", data={"email": email, "password": password})
    anon_client.cookies.update(resp.cookies)
    return resp


def test_logged_in_user_without_consent_redirected_to_terms(anon_client, pg_conn, org_id):
    webapp_queries.create_user(pg_conn, "alice@example.com", hash_password("pw"), [org_id])
    _login(anon_client, "alice@example.com", "pw")

    resp = anon_client.get("/orgs")
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/terms?next={quote('/orgs')}"


def test_accepting_terms_records_row_and_redirects_to_next(anon_client, pg_conn, org_id):
    user = webapp_queries.create_user(pg_conn, "alice@example.com", hash_password("pw"), [org_id])
    _login(anon_client, "alice@example.com", "pw")

    resp = anon_client.post("/terms/accept", data={"next": "/orgs", "authorized_data": "yes", "ai_limitations": "yes"})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/orgs"

    row = pg_conn.execute(
        "SELECT 1 FROM user_consents WHERE user_id = %s", (user["user_id"],)
    ).fetchone()
    assert row is not None


def test_orgs_accessible_after_accepting_terms(anon_client, pg_conn, org_id):
    webapp_queries.create_user(pg_conn, "alice@example.com", hash_password("pw"), [org_id])
    _login(anon_client, "alice@example.com", "pw")
    anon_client.post("/terms/accept", data={"next": "/orgs", "authorized_data": "yes", "ai_limitations": "yes"})

    # A single-org account now redirects straight to Today (webapp/routes/orgs.py) instead of
    # rendering the picker -- the real thing this test cares about is that accepting terms
    # doesn't bounce them back to /terms again, not the picker's own now-mostly-bypassed content.
    resp = anon_client.get("/orgs", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/today"


def test_terms_are_public_but_only_a_signed_in_user_can_accept(anon_client):
    # Public for app reviewers (Google, Zoom) and anyone deciding whether to join.
    resp = anon_client.get("/terms")
    assert resp.status_code == 200
    assert "Terms of service" in resp.text and 'action="/terms/accept"' not in resp.text


def test_home_is_public_with_privacy_and_terms_links(anon_client):
    resp = anon_client.get("/", follow_redirects=False)
    assert resp.status_code == 200
    assert 'href="/privacy"' in resp.text and 'href="/terms"' in resp.text and 'href="/login"' in resp.text


def test_home_sends_a_signed_in_user_to_their_work(anon_client, pg_conn, org_id):
    webapp_queries.create_user(pg_conn, "home@example.com", hash_password("correcthorse"), [org_id])
    _login(anon_client, "home@example.com", "correcthorse")
    resp = anon_client.get("/", follow_redirects=False)
    assert resp.status_code in (302, 303, 307) and resp.headers["location"] == "/orgs"


def test_accepting_terms_twice_is_idempotent(anon_client, pg_conn, org_id):
    user = webapp_queries.create_user(pg_conn, "alice@example.com", hash_password("pw"), [org_id])
    _login(anon_client, "alice@example.com", "pw")

    anon_client.post("/terms/accept", data={"next": "/orgs", "authorized_data": "yes", "ai_limitations": "yes"})
    resp = anon_client.post("/terms/accept", data={"next": "/orgs", "authorized_data": "yes", "ai_limitations": "yes"})
    assert resp.status_code == 303

    rows = pg_conn.execute(
        "SELECT 1 FROM user_consents WHERE user_id = %s", (user["user_id"],)
    ).fetchall()
    assert len(rows) == 1


def test_terms_are_explicit_about_ai_limits_and_sensitive_data(anon_client, pg_conn, org_id):
    webapp_queries.create_user(pg_conn, "pilot@example.com", hash_password("correcthorse"), [org_id])
    _login(anon_client, "pilot@example.com", "correcthorse")
    resp = anon_client.get("/terms")
    assert resp.status_code == 200
    assert "Ondatrace LLC" in resp.text and "free trial" in resp.text
    assert "does not send your content to an AI model provider" in resp.text and "Anthropic" in resp.text
    assert "monthly AI usage allowance" not in resp.text
    assert "Do not upload passwords" in resp.text
    assert "AI-generated findings" in resp.text


def test_terms_acceptance_requires_both_acknowledgments(anon_client, pg_conn, org_id):
    webapp_queries.create_user(pg_conn, "ack@example.com", hash_password("correcthorse"), [org_id])
    _login(anon_client, "ack@example.com", "correcthorse")

    resp = anon_client.post(
        "/terms/accept",
        data={"next": "/orgs", "authorized_data": "yes"},
    )
    assert resp.status_code == 400
    row = pg_conn.execute(
        "SELECT 1 FROM user_consents uc JOIN users u ON u.id = uc.user_id "
        "WHERE u.email = 'ack@example.com'"
    ).fetchone()
    assert row is None
