"""Self-service sign-up, the add-on checkout and the paid add-on switch (Accounts PRD SIGN-01..04)."""

import json

import pytest

from pmo_agents import pilot_scope
from pmo_agents.billing import plans
from pmo_agents.config import settings
from pmo_agents.entitlements import grant_entitlement


@pytest.fixture
def signup_on(monkeypatch, fake_stripe_client):
    monkeypatch.setattr(settings, "signup_enabled", True)
    for tier in ("small", "medium"):
        monkeypatch.setattr(settings, f"stripe_price_agent_{tier}", f"price_agent_{tier}")
        fake_stripe_client.add_price(f"price_agent_{tier}", plans.TIERS_BY_KEY[tier].monthly_usd * 100)
    monkeypatch.setattr(settings, "stripe_price_solo", "price_solo")
    fake_stripe_client.add_price("price_solo", 1900)


def _signup(anon_client, **overrides):
    data = {"email": "newpm@example.com", "password": "a-long-password-1", "team_name": "Acme PMO",
            "accept_terms": "yes", "accept_privacy": "yes", **overrides}
    return anon_client.post("/signup", data=data)


def _enabled(pg_conn, org_id):
    return {r["agent_name"] for r in pg_conn.execute(
        "SELECT agent_name FROM org_entitlements WHERE org_id = %s AND enabled", (org_id,)).fetchall()}


def test_signup_is_closed_by_default(anon_client):
    assert anon_client.get("/signup").status_code == 404
    assert _signup(anon_client).status_code == 404


def test_signup_creates_owner_team_session_and_budget(anon_client, pg_conn, signup_on):
    resp = _signup(anon_client)
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("/signup/check-email")
    org = pg_conn.execute("SELECT id, is_pilot, billing_exempt FROM orgs WHERE name = 'Acme PMO'").fetchone()
    assert org is not None and not org["is_pilot"] and not org["billing_exempt"]
    member = pg_conn.execute(
        "SELECT uo.is_owner FROM user_orgs uo JOIN users u ON u.id = uo.user_id "
        "WHERE lower(u.email) = 'newpm@example.com' AND uo.org_id = %s", (org["id"],)).fetchone()
    assert member["is_owner"]
    assert pg_conn.execute(
        "SELECT 1 FROM user_consents c JOIN users u ON u.id = c.user_id WHERE lower(u.email) = 'newpm@example.com'"
    ).fetchone() is not None
    # No access until Stripe confirms the trial.
    assert _enabled(pg_conn, org["id"]) == set()


@pytest.mark.parametrize("overrides, message", [
    ({"email": "not-an-email"}, "valid work email"),
    ({"password": "short"}, "at least 12 characters"),
    ({"team_name": ""}, "Enter your team"),
    ({"accept_terms": ""}, "Accept the terms"),
    ({"accept_privacy": ""}, "Tick the privacy notice box"),
])
def test_signup_rejects_bad_input_without_creating_anything(anon_client, pg_conn, signup_on, overrides, message):
    resp = _signup(anon_client, **overrides)
    assert resp.status_code == 400
    assert message in resp.text
    assert pg_conn.execute("SELECT count(*) AS n FROM orgs WHERE name = 'Acme PMO'").fetchone()["n"] == 0


def test_signup_with_a_known_email_reveals_nothing_and_creates_nothing(anon_client, pg_conn, signup_on, test_user):
    resp = _signup(anon_client, email=test_user["email"].upper(), team_name="Second Team")
    assert resp.status_code == 400
    assert "If you already have one, sign in" in resp.text
    assert pg_conn.execute("SELECT count(*) AS n FROM orgs WHERE name = 'Second Team'").fetchone()["n"] == 0


def _verify(pg_conn, user):
    pg_conn.execute("UPDATE users SET email_verified_at = now() WHERE id = %s", (user["id"],))


def test_start_page_offers_solo_and_team_without_add_ons(client, pg_conn, org_id, signup_on, test_user):
    _verify(pg_conn, test_user)
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))
    resp = client.get(f"/orgs/{org_id}/billing/start")
    assert resp.status_code == 200
    assert "Just me" in resp.text and "My team" in resp.text
    assert "Frequently bought together" not in resp.text
    assert "Coaching" not in resp.text and "Industry insights" not in resp.text
    assert "Toolkit" not in resp.text and "template" not in resp.text.lower()


def test_start_checkout_sells_the_chosen_plan_with_a_trial_and_ignores_add_ons(client, pg_conn, org_id, signup_on, fake_stripe_client,
                                                                     test_user):
    _verify(pg_conn, test_user)
    pg_conn.execute("UPDATE orgs SET billing_exempt = false, stripe_subscription_id = NULL WHERE id = %s", (org_id,))
    resp = client.post(f"/orgs/{org_id}/billing/start",
                       data={"tier": "medium", "addon": ["coaching", "not_a_plan", "agent", "coaching"]},
                       follow_redirects=False)
    assert resp.status_code == 303
    session = fake_stripe_client.checkout_sessions[-1]
    assert session["price_ids"] == ["price_agent_medium"]
    assert session["trial_period_days"] == settings.signup_trial_days
    assert session["success_url"].endswith(f"/orgs/{org_id}/welcome?checkout=done")


def test_webhook_grants_core_agents_then_revokes_on_cancel(pg_conn, org_id, signup_on):
    from webapp.routes.billing import _reconcile_entitlements
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))
    trialing = {"status": "trialing", "items": {"data": [
        {"price": {"id": "price_agent_medium"}}]}}
    _reconcile_entitlements(pg_conn, org_id, trialing)
    assert _enabled(pg_conn, org_id) == set(plans.CORE_AGENTS)
    from pmo_agents.worker import limits
    assert limits.monthly_budget_usd(pg_conn, org_id) == 0.0  # no plan funds model calls

    _reconcile_entitlements(pg_conn, org_id, {**trialing, "status": "canceled"})
    assert _enabled(pg_conn, org_id) == set()


def test_start_page_shows_each_tier_and_enterprise(client, pg_conn, org_id, signup_on, test_user):
    _verify(pg_conn, test_user)
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))
    text = client.get(f"/orgs/{org_id}/billing/start").text
    assert "$19 a month" in text and "$49 a month" in text and "$99 a month" in text
    assert "Up to 5 people" in text and "Up to 15 people" in text and "enterprise plan" in text


def test_start_checkout_needs_a_tier(client, pg_conn, org_id, signup_on, fake_stripe_client, test_user):
    _verify(pg_conn, test_user)
    pg_conn.execute("UPDATE orgs SET billing_exempt = false, stripe_subscription_id = NULL WHERE id = %s", (org_id,))
    before = len(fake_stripe_client.checkout_sessions)
    resp = client.post(f"/orgs/{org_id}/billing/start", data={"tier": "huge"}, follow_redirects=False)
    assert resp.status_code == 303 and "error=" in resp.headers["location"]
    assert len(fake_stripe_client.checkout_sessions) == before


def test_changing_tier_changes_the_seats_and_legacy_prices_keep_access(pg_conn, org_id, signup_on, monkeypatch):
    from webapp.routes.billing import _reconcile_entitlements
    from pmo_agents.worker import limits
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))
    sub = lambda *ids: {"status": "active", "items": {"data": [{"price": {"id": i}} for i in ids]}}
    tier = lambda: pg_conn.execute("SELECT plan_tier FROM orgs WHERE id = %s", (org_id,)).fetchone()["plan_tier"]
    monkeypatch.setattr(settings, "stripe_legacy_price_ids", "price_old_79, price_old_299")
    _reconcile_entitlements(pg_conn, org_id, sub("price_old_299"))  # a retired price still grants access
    assert _enabled(pg_conn, org_id) == set(plans.CORE_AGENTS) and tier() is None
    _reconcile_entitlements(pg_conn, org_id, sub("price_agent_small"))
    assert tier() == "small"
    assert limits.monthly_budget_usd(pg_conn, org_id) == 0.0

    monkeypatch.setattr(settings, "stripe_price_agent", "price_agent_flat")
    _reconcile_entitlements(pg_conn, org_id, sub("price_agent_flat"))
    assert _enabled(pg_conn, org_id) == set(plans.CORE_AGENTS)
    assert limits.monthly_budget_usd(pg_conn, org_id) == 0.0


@pytest.mark.parametrize("paused", [[], ["coaching", "industry_watch"]])
def test_add_on_is_available_only_to_teams_that_bought_it(pg_conn, org_id, monkeypatch, paused):
    monkeypatch.setattr(settings, "pilot_paused_features", paused)
    other_org_id = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"])
    grant_entitlement(pg_conn, org_id, "coaching")
    assert pilot_scope.available("coaching", pg_conn, org_id)
    assert not pilot_scope.available("coaching", pg_conn, other_org_id)
    assert not pilot_scope.available("industry_watch", pg_conn, org_id)
    assert not pilot_scope.available("coaching")


@pytest.mark.parametrize("paused", [[], ["coaching", "industry_watch"]])
def test_add_on_pages_open_only_for_buyers(client, pg_conn, org_id, monkeypatch, paused):
    monkeypatch.setattr(settings, "pilot_paused_features", paused)
    assert client.get(f"/orgs/{org_id}/coaching").status_code == 404
    grant_entitlement(pg_conn, org_id, "coaching")
    assert client.get(f"/orgs/{org_id}/coaching").status_code == 200
    assert client.get(f"/orgs/{org_id}/industry").status_code == 404


def test_welcome_page_waits_for_stripe_then_shows_next_steps(client, pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET stripe_customer_id = 'cus_1' WHERE id = %s", (org_id,))
    pg_conn.execute("UPDATE org_entitlements SET enabled = false WHERE org_id = %s", (org_id,))
    assert "confirming your trial" in client.get(f"/orgs/{org_id}/welcome").text
    grant_entitlement(pg_conn, org_id, "status")
    page = client.get(f"/orgs/{org_id}/welcome").text
    assert "Connect your tools" in page and "Open Today" in page


def test_checkout_session_payload_carries_the_trial(monkeypatch):
    from pmo_agents.billing.stripe_client import RealStripeClient
    captured = {}

    class Sessions:
        def create(self, params):
            captured.update(params)
            return type("S", (), {"url": "https://checkout"})()

    client = RealStripeClient.__new__(RealStripeClient)
    client._client = type("C", (), {"v1": type("V", (), {"checkout": type("K", (), {"sessions": Sessions()})()})()})()
    client.create_checkout_session("cus", "org", ["price_agent"], "s", "c", trial_period_days=14)
    assert captured["subscription_data"] == {"metadata": {"org_id": "org"}, "trial_period_days": 14}
    assert json.dumps(captured)


def _link_from(fake_email_sender):
    import re
    body = fake_email_sender.sent[-1]["body"] if isinstance(fake_email_sender.sent[-1], dict) else fake_email_sender.sent[-1][2]
    return re.search(r"/verify-email#token=([\w-]+)", body).group(1)


def test_signup_emails_a_one_time_link_and_trial_waits_for_it(anon_client, pg_conn, signup_on, fake_email_sender):
    resp = _signup(anon_client)
    anon_client.cookies.update(resp.cookies)
    org_id = str(pg_conn.execute("SELECT id FROM orgs WHERE name = 'Acme PMO'").fetchone()["id"])
    # Until the email is confirmed the trial can't start.
    blocked = anon_client.get(f"/orgs/{org_id}/billing/start")
    assert blocked.status_code == 303 and blocked.headers["location"] == "/signup/check-email"
    assert "newpm@example.com" in anon_client.get("/signup/check-email").text
    token = _link_from(fake_email_sender)

    done = anon_client.post("/verify-email", data={"token": token})
    assert done.status_code == 303 and done.headers["location"] == f"/orgs/{org_id}/billing/start"
    assert anon_client.get(f"/orgs/{org_id}/billing/start").status_code == 200
    # The link works once.
    again = anon_client.post("/verify-email", data={"token": token})
    assert again.headers["location"].startswith("/verify-email?error=")
    # The beta welcome is for Lite signups only.
    assert not any(m[1].startswith("Welcome to Ondatrace") for m in fake_email_sender.sent)


def test_a_wrong_or_expired_link_verifies_nobody(anon_client, pg_conn, signup_on, fake_email_sender):
    resp = _signup(anon_client)
    token = _link_from(fake_email_sender)
    pg_conn.execute("UPDATE email_verification_tokens SET expires_at = now() - interval '1 minute'")
    assert anon_client.post("/verify-email", data={"token": token}).headers["location"].startswith("/verify-email?error=")
    assert anon_client.post("/verify-email", data={"token": "made-up"}).headers["location"].startswith("/verify-email?error=")
    assert pg_conn.execute("SELECT email_verified_at FROM users WHERE lower(email) = 'newpm@example.com'"
                           ).fetchone()["email_verified_at"] is None


def test_existing_accounts_count_as_verified(pg_conn):
    from webapp.routes.signup import email_verified
    row = pg_conn.execute(
        "INSERT INTO users (email, password_hash, email_verified_at) VALUES ('old@example.com', 'x', now()) RETURNING id"
    ).fetchone()
    assert email_verified(pg_conn, row["id"])
