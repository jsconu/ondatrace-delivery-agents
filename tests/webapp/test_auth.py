import re

from webapp import queries as webapp_queries
from webapp.auth import hash_password


def test_login_success_sets_cookie_and_redirects(anon_client, pg_conn):
    """A freshly created (role-unset) user's login now detours through the role questionnaire
    first -- intended behavior change (Phase 52), not incidental breakage."""
    webapp_queries.create_user(pg_conn, "alice@example.com", hash_password("correcthorse"), [])
    resp = anon_client.post("/login", data={"email": "alice@example.com", "password": "correcthorse"})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/onboarding/role?next=/orgs"
    assert "session_token" in resp.cookies


def test_login_with_role_already_set_skips_onboarding(anon_client, pg_conn):
    user = webapp_queries.create_user(pg_conn, "bob@example.com", hash_password("correcthorse"), [])
    webapp_queries.set_user_role(pg_conn, user["user_id"], "project_manager")
    resp = anon_client.post("/login", data={"email": "bob@example.com", "password": "correcthorse"})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/orgs"


def test_login_with_role_skipped_previously_still_skips_onboarding(anon_client, pg_conn):
    user = webapp_queries.create_user(pg_conn, "carol@example.com", hash_password("correcthorse"), [])
    webapp_queries.set_user_role(pg_conn, user["user_id"], "skipped")
    resp = anon_client.post("/login", data={"email": "carol@example.com", "password": "correcthorse"})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/orgs"


def test_login_with_exactly_one_org_skips_the_picker_and_lands_on_today(anon_client, pg_conn, org_id):
    """The user's own "when I log in it should just go to the Today sub tab" request,
    reconciled with real multi-org support: a user in exactly one org skips the picker
    entirely."""
    user = webapp_queries.create_user(pg_conn, "dana@example.com", hash_password("correcthorse"), [org_id])
    webapp_queries.set_user_role(pg_conn, user["user_id"], "project_manager")
    resp = anon_client.post("/login", data={"email": "dana@example.com", "password": "correcthorse"})
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/today"


def test_login_with_multiple_orgs_still_shows_the_picker(anon_client, pg_conn, org_id):
    org_id_2 = webapp_queries.create_org(pg_conn, "Second Org")
    user = webapp_queries.create_user(pg_conn, "erin@example.com", hash_password("correcthorse"), [org_id, org_id_2])
    webapp_queries.set_user_role(pg_conn, user["user_id"], "project_manager")
    resp = anon_client.post("/login", data={"email": "erin@example.com", "password": "correcthorse"})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/orgs"


def test_login_with_a_specific_next_destination_is_never_overridden_by_the_shortcut(anon_client, pg_conn, org_id):
    user = webapp_queries.create_user(pg_conn, "frank@example.com", hash_password("correcthorse"), [org_id])
    webapp_queries.set_user_role(pg_conn, user["user_id"], "project_manager")
    resp = anon_client.post(
        "/login", data={"email": "frank@example.com", "password": "correcthorse", "next": f"/orgs/{org_id}/projects"},
    )
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/projects"


def test_login_failure_wrong_password(anon_client, pg_conn):
    webapp_queries.create_user(pg_conn, "alice@example.com", hash_password("correcthorse"), [])
    resp = anon_client.post("/login", data={"email": "alice@example.com", "password": "wrong"})
    assert resp.status_code == 303
    assert "/login" in resp.headers["location"]
    assert "session_token" not in resp.cookies


def test_login_failure_unknown_email(anon_client):
    resp = anon_client.post("/login", data={"email": "nobody@example.com", "password": "whatever"})
    assert resp.status_code == 303
    assert "/login" in resp.headers["location"]
    assert "session_token" not in resp.cookies


def test_login_failure_error_is_announced_via_role_alert(anon_client):
    resp = anon_client.post("/login", data={"email": "nobody@example.com", "password": "whatever"})
    follow = anon_client.get(resp.headers["location"])
    assert 'role="alert"' in follow.text


def test_login_page_is_invite_only_while_signup_is_off(anon_client):
    resp = anon_client.get("/login")
    assert 'href="/signup"' not in resp.text
    assert "by invitation" in resp.text


def test_login_page_links_to_signup_when_it_is_on(anon_client, monkeypatch):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "signup_enabled", True)
    assert 'href="/signup"' in anon_client.get("/login").text


def test_logout_clears_session_and_blocks_further_access(anon_client, pg_conn, org_id):
    webapp_queries.create_user(pg_conn, "alice@example.com", hash_password("pw"), [org_id])
    login_resp = anon_client.post("/login", data={"email": "alice@example.com", "password": "pw"})
    anon_client.cookies.update(login_resp.cookies)

    logout_resp = anon_client.post("/logout")
    assert logout_resp.status_code == 303
    assert logout_resp.headers["location"] == "/login"

    protected_resp = anon_client.get(f"/orgs/{org_id}/projects")
    assert protected_resp.status_code == 303
    assert "/login" in protected_resp.headers["location"]


def test_unauthenticated_request_redirects_to_login(anon_client, org_id):
    resp = anon_client.get(f"/orgs/{org_id}/projects")
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/login")


def test_org_access_denied_for_org_user_does_not_belong_to(client, pg_conn):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    resp = client.get(f"/orgs/{other_org_row['id']}/projects")
    assert resp.status_code == 403


def test_cli_created_user_can_log_in(anon_client, pg_conn, org_id):
    webapp_queries.create_user(pg_conn, "opuser@example.com", hash_password("opsecret"), [org_id])
    resp = anon_client.post("/login", data={"email": "opuser@example.com", "password": "opsecret"})
    assert resp.status_code == 303
    # a freshly-provisioned CLI account has role_category unset too -- same first-login detour
    assert resp.headers["location"] == "/onboarding/role?next=/orgs"


def test_login_is_case_insensitive_on_email(anon_client, pg_conn):
    webapp_queries.create_user(pg_conn, "Alice@Example.com", hash_password("pw"), [])
    resp = anon_client.post("/login", data={"email": "alice@example.com", "password": "pw"})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/onboarding/role?next=/orgs"


def test_approve_draft_records_real_logged_in_user_as_approver(client, pg_conn, org_id, test_user):
    from tests.fixtures.comms_fixtures import seed_comms_draft

    draft_id = seed_comms_draft(pg_conn, org_id=org_id)

    client.post(f"/orgs/{org_id}/drafts/{draft_id}/approve")

    row = pg_conn.execute(
        "SELECT approved_by FROM comms_drafts WHERE id = %s", (draft_id,)
    ).fetchone()
    assert row["approved_by"] == test_user["email"]


def test_create_user_first_grant_for_a_brand_new_org_becomes_owner(pg_conn):
    """webapp_queries.create_user's per-org loop uses the same owner-fallback helper
    grant_org_access does (Phase 56) -- the first-ever grant for an org always becomes its Owner."""
    org_id = webapp_queries.create_org(pg_conn, "Fresh Org")
    user = webapp_queries.create_user(pg_conn, "first@example.com", hash_password("pw"), [org_id])
    row = pg_conn.execute(
        "SELECT is_owner FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user["user_id"]),
    ).fetchone()
    assert row["is_owner"] is True


def test_create_user_second_grant_for_the_same_org_is_a_plain_member(pg_conn):
    org_id = webapp_queries.create_org(pg_conn, "Fresh Org 2")
    webapp_queries.create_user(pg_conn, "first2@example.com", hash_password("pw"), [org_id])
    second = webapp_queries.create_user(pg_conn, "second2@example.com", hash_password("pw"), [org_id])
    row = pg_conn.execute(
        "SELECT is_owner FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, second["user_id"]),
    ).fetchone()
    assert row["is_owner"] is False


def test_grant_org_access_first_grant_becomes_owner_second_does_not(pg_conn):
    """The CLI-driven `grant-org` path -- same owner-fallback helper, exercised via the other of
    the two call sites that use it."""
    org_id = webapp_queries.create_org(pg_conn, "Fresh Org 3")
    webapp_queries.create_user(pg_conn, "cli-first@example.com", hash_password("pw"), [])
    webapp_queries.create_user(pg_conn, "cli-second@example.com", hash_password("pw"), [])

    webapp_queries.grant_org_access(pg_conn, "cli-first@example.com", org_id)
    webapp_queries.grant_org_access(pg_conn, "cli-second@example.com", org_id)

    first_row = pg_conn.execute(
        "SELECT is_owner FROM user_orgs uo JOIN users u ON u.id = uo.user_id "
        "WHERE uo.org_id = %s AND u.email = 'cli-first@example.com'", (org_id,),
    ).fetchone()
    second_row = pg_conn.execute(
        "SELECT is_owner FROM user_orgs uo JOIN users u ON u.id = uo.user_id "
        "WHERE uo.org_id = %s AND u.email = 'cli-second@example.com'", (org_id,),
    ).fetchone()
    assert first_row["is_owner"] is True
    assert second_row["is_owner"] is False


def test_password_reset_explains_when_outbound_email_is_unavailable(
    anon_client, pg_conn
):
    from webapp.deps import get_email_sender
    from webapp.main import app

    class UnconfiguredEmailSender:
        configured = False

        def send(self, to_addresses, subject, body):
            raise AssertionError("send should not be attempted when email is unconfigured")

    app.dependency_overrides[get_email_sender] = lambda: UnconfiguredEmailSender()
    resp = anon_client.post(
        "/forgot-password", data={"email": "someone@example.com"}
    )
    assert resp.status_code == 303
    follow = anon_client.get(resp.headers["location"])
    assert "not configured for this pilot deployment" in follow.text


def test_logged_in_user_can_change_temporary_password(anon_client, pg_conn, org_id):
    user = webapp_queries.create_user(
        pg_conn, "pilot-change@example.com", hash_password("temporary-pass-123"), [org_id]
    )
    webapp_queries.set_user_role(pg_conn, user["user_id"], "project_manager")
    login = anon_client.post(
        "/login",
        data={"email": "pilot-change@example.com", "password": "temporary-pass-123"},
    )
    anon_client.cookies.update(login.cookies)

    resp = anon_client.post(
        "/account/password",
        data={
            "current_password": "temporary-pass-123",
            "new_password": "new-secure-pass-456",
            "confirm_password": "new-secure-pass-456",
        },
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/account/password?message=")
    anon_client.cookies.update(resp.cookies)

    anon_client.post("/logout")
    relogin = anon_client.post(
        "/login",
        data={"email": "pilot-change@example.com", "password": "new-secure-pass-456"},
    )
    assert relogin.status_code == 303


def test_change_password_rejects_wrong_current_password(anon_client, pg_conn, org_id):
    user = webapp_queries.create_user(
        pg_conn, "pilot-wrong@example.com", hash_password("temporary-pass-123"), [org_id]
    )
    webapp_queries.set_user_role(pg_conn, user["user_id"], "project_manager")
    login = anon_client.post(
        "/login",
        data={"email": "pilot-wrong@example.com", "password": "temporary-pass-123"},
    )
    anon_client.cookies.update(login.cookies)

    resp = anon_client.post(
        "/account/password",
        data={
            "current_password": "wrong-password",
            "new_password": "new-secure-pass-456",
            "confirm_password": "new-secure-pass-456",
        },
    )
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]


def test_two_factor_login_needs_the_code_after_the_password(anon_client, pg_conn):
    from webapp import two_factor
    user = webapp_queries.create_user(pg_conn, "dana@example.com", hash_password("correcthorse"), [])
    webapp_queries.set_user_role(pg_conn, user["user_id"], "skipped")
    uid = str(user["user_id"])
    secret = two_factor.start_setup(pg_conn, uid)
    assert two_factor.confirm_setup(pg_conn, uid, two_factor.code_now(secret))
    pg_conn.execute("UPDATE users SET totp_last_step = 0 WHERE id = %s", (uid,))  # so the current code is unused again

    resp = anon_client.post("/login", data={"email": "dana@example.com", "password": "correcthorse"})
    assert resp.status_code == 303 and resp.headers["location"] == "/login/verify"
    assert "session_token" not in resp.cookies          # no session until the code is right

    wrong = anon_client.post("/login/verify", data={"code": "123456" if two_factor.code_now(secret) != "123456" else "654321"})
    assert "/login/verify?error=" in wrong.headers["location"] and "session_token" not in wrong.cookies

    ok = anon_client.post("/login/verify", data={"code": two_factor.code_now(secret)})
    assert ok.headers["location"] == "/orgs" and "session_token" in ok.cookies


def test_email_code_is_a_backup_to_the_app(anon_client, pg_conn, fake_email_sender):
    from webapp import two_factor
    user = webapp_queries.create_user(pg_conn, "erin@example.com", hash_password("correcthorse"), [])
    webapp_queries.set_user_role(pg_conn, user["user_id"], "skipped")
    uid = str(user["user_id"])
    secret = two_factor.start_setup(pg_conn, uid)
    assert two_factor.confirm_setup(pg_conn, uid, two_factor.code_now(secret))

    anon_client.post("/login", data={"email": "erin@example.com", "password": "correcthorse"})
    assert "Email me a code" in anon_client.get("/login/verify").text

    sent = anon_client.post("/login/verify/email")
    assert sent.headers["location"].startswith("/login/verify?message=")
    (to, subject, body), = fake_email_sender.sent
    assert to == ["erin@example.com"] and "sign-in code" in subject
    code = re.search(r"(\d{6})", body).group(1)

    ok = anon_client.post("/login/verify", data={"code": code})
    assert ok.headers["location"] == "/orgs" and "session_token" in ok.cookies


def test_email_code_from_another_sign_in_does_not_work(anon_client, pg_conn):
    from webapp import two_factor
    user = webapp_queries.create_user(pg_conn, "finn@example.com", hash_password("correcthorse"), [])
    uid = str(user["user_id"])
    secret = two_factor.start_setup(pg_conn, uid)
    assert two_factor.confirm_setup(pg_conn, uid, two_factor.code_now(secret))
    other = two_factor.create_challenge(pg_conn, uid, None)

    anon_client.post("/login", data={"email": "finn@example.com", "password": "correcthorse"})
    resp = anon_client.post("/login/verify", data={"code": two_factor.email_code(other)})
    assert "session_token" not in resp.cookies


def test_email_code_that_cannot_be_sent_says_so(anon_client, pg_conn, fake_email_sender, monkeypatch):
    from webapp import two_factor
    user = webapp_queries.create_user(pg_conn, "hana@example.com", hash_password("correcthorse"), [])
    uid = str(user["user_id"])
    secret = two_factor.start_setup(pg_conn, uid)
    assert two_factor.confirm_setup(pg_conn, uid, two_factor.code_now(secret))
    monkeypatch.setattr(fake_email_sender, "send", lambda *args, **kwargs: False)

    anon_client.post("/login", data={"email": "hana@example.com", "password": "correcthorse"})
    resp = anon_client.post("/login/verify/email")
    assert "/login/verify?error=" in resp.headers["location"]


def test_email_code_option_hidden_without_mail(anon_client, pg_conn, fake_email_sender):
    from webapp import two_factor
    user = webapp_queries.create_user(pg_conn, "gus@example.com", hash_password("correcthorse"), [])
    uid = str(user["user_id"])
    secret = two_factor.start_setup(pg_conn, uid)
    assert two_factor.confirm_setup(pg_conn, uid, two_factor.code_now(secret))
    fake_email_sender.configured = False

    anon_client.post("/login", data={"email": "gus@example.com", "password": "correcthorse"})
    assert "Email me a code" not in anon_client.get("/login/verify").text
    resp = anon_client.post("/login/verify/email")
    assert "/login/verify?error=" in resp.headers["location"] and not fake_email_sender.sent


def test_verify_page_without_a_pending_sign_in_goes_back_to_login(anon_client):
    assert anon_client.get("/login/verify").headers["location"] == "/login"


def test_privacy_notice_is_public_and_linked(anon_client):
    resp = anon_client.get("/privacy")
    assert resp.status_code == 200 and "Privacy notice" in resp.text and "Anthropic" in resp.text
    assert 'href="/privacy"' in resp.text
