import pytest

from tests.fixtures.personas import FakeLLMClient, text_result
from webapp import queries as webapp_queries
from webapp.auth import create_session, hash_password
from webapp.deps import get_llm_client
from webapp.main import app
from webapp.terms import TERMS_VERSION


def _script(results):
    app.dependency_overrides[get_llm_client] = lambda: FakeLLMClient(results)


def test_help_view_empty_state_for_new_user(client):
    resp = client.get("/help")
    assert resp.status_code == 200
    assert "chat-log" in resp.text


def test_help_submit_persists_turn_and_get_shows_both_messages(client):
    _script([text_result("Click the Close project button on the project detail page.")])

    resp = client.post("/help", data={"message": "How do I close a project?"})
    assert resp.status_code == 200  # follows the redirect

    assert "How do I close a project?" in resp.text
    assert "Click the Close project button on the project detail page." in resp.text


def test_help_link_appears_in_header_on_an_unrelated_page(anon_client, pg_conn):
    # Uses a REAL login (not the `client` fixture's get_current_user override, which bypasses the
    # real function body and never sets request.state.user -- so _inject_user's context processor
    # never sees a user under that fixture) so the header's {% if user %} block actually renders.
    webapp_queries.create_user(pg_conn, "alice@example.com", hash_password("pw"), [])
    pg_conn.execute(
        "INSERT INTO user_consents (user_id, terms_version) "
        "SELECT id, %s FROM users WHERE email = 'alice@example.com'",
        (TERMS_VERSION,),
    )
    login_resp = anon_client.post("/login", data={"email": "alice@example.com", "password": "pw"})
    anon_client.cookies.update(login_resp.cookies)

    resp = anon_client.get("/orgs")  # any page, to prove the link is global, not just on /help itself
    assert resp.status_code == 200
    assert 'href="/help"' in resp.text


def test_help_view_redirects_when_not_authenticated(anon_client):
    resp = anon_client.get("/help")
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")


def test_help_view_redirects_to_terms_when_not_accepted(anon_client, pg_conn):
    row = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id",
        ("no-terms@example.com", "unused"),
    ).fetchone()
    user_id = str(row["id"])
    token = create_session(pg_conn, user_id)
    anon_client.cookies.set("session_token", token)

    resp = anon_client.get("/help")
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/terms")

@pytest.mark.parametrize("setting,value", [("support_self_service_only", True), ("server_ai_enabled", False)])
def test_self_service_help_skips_transcript_and_model(client, monkeypatch, setting, value):
    from pmo_agents.config import settings
    from webapp.routes import help as help_routes

    def forbidden(*args, **kwargs):
        raise AssertionError("self-service help must not read chat history or call a model")

    monkeypatch.setattr(settings, setting, value)
    monkeypatch.setattr(help_routes, "fetch_transcript", forbidden)
    monkeypatch.setattr(help_routes, "run_help_turn", forbidden)
    assert client.get("/help").status_code == 200
    response = client.post("/help", data={"message": "Help with my account"})
    assert response.status_code == 200
    assert "Product help and support" in response.text
