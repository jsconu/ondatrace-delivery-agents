import re
from urllib.parse import unquote

from webapp import queries
from webapp.auth import hash_password


def test_forgot_password_sends_a_reset_email_for_a_real_account(anon_client, pg_conn, fake_email_sender):
    queries.create_user(pg_conn, "reset-me@example.com", hash_password("originalpass1"), [])

    resp = anon_client.post("/forgot-password", data={"email": "reset-me@example.com"})
    assert resp.status_code == 303
    assert "message=" in resp.headers["location"]

    assert len(fake_email_sender.sent) == 1
    to_addresses, subject, body = fake_email_sender.sent[0]
    assert to_addresses == ["reset-me@example.com"]
    assert "reset" in subject.lower()
    match = re.search(r"/reset-password#token=(\S+)", body)
    assert match, body


def test_forgot_password_gives_the_same_message_for_an_unknown_email(anon_client, fake_email_sender):
    resp = anon_client.post("/forgot-password", data={"email": "nobody-here@example.com"})
    assert resp.status_code == 303
    assert "message=" in resp.headers["location"]
    assert len(fake_email_sender.sent) == 0  # never reveals whether the address is registered


def test_full_reset_flow_changes_password_and_invalidates_existing_sessions(
    anon_client, pg_conn, fake_email_sender,
):
    user = queries.create_user(pg_conn, "reset-flow@example.com", hash_password("originalpass1"), [])
    user_id = user["user_id"]

    # A real login session that must NOT survive the reset.
    login_resp = anon_client.post(
        "/login", data={"email": "reset-flow@example.com", "password": "originalpass1"},
    )
    assert login_resp.status_code == 303
    session_count_before = pg_conn.execute(
        "SELECT count(*) c FROM sessions WHERE user_id = %s", (user_id,)
    ).fetchone()["c"]
    assert session_count_before == 1

    anon_client.post("/forgot-password", data={"email": "reset-flow@example.com"})
    _, _, body = fake_email_sender.sent[0]
    token = re.search(r"/reset-password#token=(\S+)", body).group(1)

    reset_resp = anon_client.post("/reset-password", data={"token": token, "password": "brandnewpass2"})
    assert reset_resp.status_code == 303
    assert reset_resp.headers["location"].startswith("/login")

    session_count_after = pg_conn.execute(
        "SELECT count(*) c FROM sessions WHERE user_id = %s", (user_id,)
    ).fetchone()["c"]
    assert session_count_after == 0

    # Old password no longer works; new one does.
    old_login = anon_client.post(
        "/login", data={"email": "reset-flow@example.com", "password": "originalpass1"},
    )
    assert "error=" in old_login.headers["location"]

    new_login = anon_client.post(
        "/login", data={"email": "reset-flow@example.com", "password": "brandnewpass2"},
    )
    assert new_login.status_code == 303
    assert "error=" not in new_login.headers["location"]


def test_reset_token_is_single_use(anon_client, pg_conn, fake_email_sender):
    queries.create_user(pg_conn, "single-use@example.com", hash_password("originalpass1"), [])
    anon_client.post("/forgot-password", data={"email": "single-use@example.com"})
    _, _, body = fake_email_sender.sent[0]
    token = re.search(r"/reset-password#token=(\S+)", body).group(1)

    first = anon_client.post("/reset-password", data={"token": token, "password": "firstnewpass1"})
    assert first.status_code == 303
    assert first.headers["location"].startswith("/login")

    second = anon_client.post("/reset-password", data={"token": token, "password": "secondnewpass2"})
    assert second.status_code == 303
    assert second.headers["location"].startswith("/forgot-password")
    assert "invalid or has expired" in unquote(second.headers["location"])


def test_reset_rejects_a_too_short_password_without_burning_the_token(anon_client, pg_conn, fake_email_sender):
    queries.create_user(pg_conn, "short-pass@example.com", hash_password("originalpass1"), [])
    anon_client.post("/forgot-password", data={"email": "short-pass@example.com"})
    _, _, body = fake_email_sender.sent[0]
    token = re.search(r"/reset-password#token=(\S+)", body).group(1)

    rejected = anon_client.post("/reset-password", data={"token": token, "password": "short"})
    assert rejected.status_code == 400
    assert "Password must be at least 8 characters." in rejected.text
    assert token in rejected.text
    assert "location" not in rejected.headers

    # The token must still be valid -- the earlier failed attempt didn't consume it.
    accepted = anon_client.post("/reset-password", data={"token": token, "password": "longenoughpass1"})
    assert accepted.status_code == 303
    assert accepted.headers["location"].startswith("/login")


def test_unknown_reset_token_is_rejected(anon_client):
    resp = anon_client.post("/reset-password", data={"token": "bogus-token", "password": "longenoughpass1"})
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/forgot-password")


def test_reset_email_keeps_bearer_out_of_http_query_string(anon_client, pg_conn, fake_email_sender):
    queries.create_user(pg_conn, "fragment-reset@example.com", hash_password("originalpass1"), [])
    anon_client.post("/forgot-password", data={"email": "fragment-reset@example.com"})
    _, _, body = fake_email_sender.sent[0]
    assert "/reset-password#token=" in body
    assert "/reset-password?token=" not in body


def test_reset_get_never_receives_or_renders_the_fragment_token(anon_client):
    resp = anon_client.get("/reset-password")
    assert resp.status_code == 200
    assert 'id="reset-token" type="hidden" name="token" value=""' in resp.text
    assert resp.headers["referrer-policy"] == "no-referrer"
