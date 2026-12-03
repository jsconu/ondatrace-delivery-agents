import pytest
from fastapi.testclient import TestClient

from webapp import queries as webapp_queries
from webapp.auth import get_current_user, hash_password
from webapp.deps import get_db, get_stripe_client
from webapp.main import app
from webapp.terms import TERMS_VERSION


@pytest.fixture()
def operator_client(pg_conn, test_user, fake_stripe_client):
    """Same shape as the shared `client` fixture, but the overridden get_current_user carries
    is_operator=True -- require_operator (and everything chained through require_terms_accepted)
    reads it straight off this dict, same as the real DB-backed SELECT would."""
    operator_user = {**test_user, "is_operator": True}

    def _override_get_db():
        yield pg_conn

    def _override_get_current_user():
        return operator_user

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = _override_get_current_user
    app.dependency_overrides[get_stripe_client] = lambda: fake_stripe_client
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_submit_feedback_persists_and_redirects(client, pg_conn, test_user):
    resp = client.post("/feedback", data={"page_path": "/help", "message": "Great feature!"})
    assert resp.status_code == 200  # follows the redirect

    row = pg_conn.execute(
        "SELECT page_path, message, user_email, status FROM page_feedback"
    ).fetchone()
    assert row["page_path"] == "/help"
    assert row["message"] == "Great feature!"
    assert row["user_email"] == test_user["email"]
    assert row["status"] == "new"


def test_submit_feedback_blank_message_creates_no_row(client, pg_conn):
    resp = client.post("/feedback", data={"page_path": "/help", "message": "   "})
    assert resp.status_code == 200

    count = pg_conn.execute("SELECT count(*) AS c FROM page_feedback").fetchone()["c"]
    assert count == 0


def test_submit_feedback_unauthenticated_redirects_to_login(anon_client):
    resp = anon_client.post("/feedback", data={"page_path": "/orgs", "message": "hi"})
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")


def test_feedback_sent_confirmation_renders_for_a_real_logged_in_user(anon_client, pg_conn):
    # Uses a REAL login (not the `client` fixture's get_current_user override, which bypasses the
    # real function body and never sets request.state.user -- so the footer's {% if user %} gate
    # never renders under that fixture) -- same pattern already established in
    # test_help_routes.py::test_help_link_appears_in_header_on_an_unrelated_page.
    webapp_queries.create_user(pg_conn, "alice@example.com", hash_password("pw"), [])
    pg_conn.execute(
        "INSERT INTO user_consents (user_id, terms_version) "
        "SELECT id, %s FROM users WHERE email = 'alice@example.com'",
        (TERMS_VERSION,),
    )
    login_resp = anon_client.post("/login", data={"email": "alice@example.com", "password": "pw"})
    anon_client.cookies.update(login_resp.cookies)

    feedback_resp = anon_client.post(
        "/feedback", data={"page_path": "/orgs", "message": "Loving this"}, follow_redirects=True,
    )
    assert feedback_resp.status_code == 200
    assert "Thanks for the feedback!" in feedback_resp.text
    assert 'action="/feedback"' in feedback_resp.text  # the footer form itself is present


def test_admin_feedback_forbidden_for_non_operator(client):
    resp = client.get("/admin/feedback")
    assert resp.status_code == 403


def test_admin_feedback_forbidden_for_non_operator_on_post(client, pg_conn):
    row = pg_conn.execute(
        "INSERT INTO page_feedback (user_email, page_path, message) "
        "VALUES ('a@example.com', '/orgs', 'hi') RETURNING id"
    ).fetchone()
    resp = client.post(f"/admin/feedback/{row['id']}/reviewed")
    assert resp.status_code == 403


def test_operator_sees_feedback_and_can_filter_and_mark_reviewed(operator_client, pg_conn):
    operator_client.post("/feedback", data={"page_path": "/help", "message": "Needs a filter"})
    row = pg_conn.execute("SELECT id FROM page_feedback").fetchone()

    all_resp = operator_client.get("/admin/feedback")
    assert all_resp.status_code == 200
    assert "Needs a filter" in all_resp.text
    assert "badge-new" in all_resp.text

    reviewed_resp = operator_client.get("/admin/feedback?status=reviewed")
    assert "No feedback matching that filter yet." in reviewed_resp.text

    mark_resp = operator_client.post(f"/admin/feedback/{row['id']}/reviewed")
    assert mark_resp.status_code == 200

    status = pg_conn.execute(
        "SELECT status FROM page_feedback WHERE id = %s", (row["id"],)
    ).fetchone()["status"]
    assert status == "reviewed"

    new_resp = operator_client.get("/admin/feedback?status=new")
    assert "No feedback matching that filter yet." in new_resp.text


def test_admin_feedback_empty_state(operator_client):
    resp = operator_client.get("/admin/feedback")
    assert resp.status_code == 200
    assert "No feedback yet." in resp.text
