"""Lite signup and paid transition behavior. Requires PostgreSQL fixture/migrations."""
import pytest

from pmo_agents.config import settings
from pmo_agents.billing.lite_policy import AccountPlan
from pmo_agents.billing.lite_store import account_plan
from pmo_agents.billing import plans


@pytest.fixture
def lite_signup_on(monkeypatch):
    monkeypatch.setattr(settings, "signup_lite_enabled", True)


def test_lite_signup_closed_by_default(anon_client):
    assert settings.signup_lite_enabled is False
    assert anon_client.get("/signup").status_code == 404


def test_lite_signup_link_appears_when_lite_flag_enabled(anon_client, lite_signup_on):
    assert 'href="/signup"' in anon_client.get("/login").text
    response = anon_client.get("/signup")
    assert response.status_code == 200
    signup = response.text
    assert "No credit card required." in signup
    assert "Get the bigger picture across your projects" in signup
    assert "add Ondatrace as an MCP connector in Claude" in signup
    assert "one custom connector slot" not in signup


def test_lite_signup_verification_and_returning_login_without_a_card(
    anon_client, pg_conn, lite_signup_on, fake_email_sender, monkeypatch,
):
    import re

    from pmo_agents.worker.limits import budget_reached, monthly_budget_usd

    monkeypatch.setattr(settings, "signup_enabled", False)
    monkeypatch.setattr(settings, "mcp_lite_access_enabled", False)
    response = anon_client.post("/signup", data={
        "email": "lite-new@example.com", "password": "a-long-password-123",
        "team_name": "Lite Test", "accept_terms": "yes", "accept_privacy": "yes", "paid_claude": "yes",
    }, follow_redirects=False)
    assert response.status_code == 303
    row = pg_conn.execute(
        "SELECT o.id AS org_id, u.id AS user_id, u.email_verified_at, o.stripe_customer_id "
        "FROM orgs o JOIN user_orgs uo ON uo.org_id=o.id "
        "JOIN users u ON u.id=uo.user_id WHERE u.email=%s",
        ("lite-new@example.com",),
    ).fetchone()
    assert row is not None and row["email_verified_at"] is None
    assert row["stripe_customer_id"] is None
    assert account_plan(pg_conn, str(row["org_id"])) is None
    assert monthly_budget_usd(pg_conn, str(row["org_id"])) == 0.0
    assert budget_reached(pg_conn, str(row["org_id"]))
    owner_path = f"/orgs/{row['org_id']}"
    today = anon_client.get(f"{owner_path}/today", follow_redirects=False)
    assert today.headers["location"] == f"{owner_path}/lite/start"
    for path in ("/billing/setup?blocked=1", "/billing/choose-agents"):
        stale = anon_client.get(f"{owner_path}{path}", follow_redirects=False)
        assert stale.status_code == 303
        assert stale.headers["location"] == f"{owner_path}/lite/start"
    assert anon_client.get(f"{owner_path}/lite/start", follow_redirects=False).headers["location"] == "/signup/check-email"

    # A signup by itself cannot turn on a plan before email confirmation.
    blocked = anon_client.post(f"/orgs/{row['org_id']}/lite/start", follow_redirects=False)
    assert blocked.status_code == 303
    assert blocked.headers["location"] == "/signup/check-email"
    message = fake_email_sender.sent[-1]
    body = message["body"] if isinstance(message, dict) else message[2]
    assert "free Ondatrace Lite beta" in body
    token = re.search(r"/verify-email#token=([\w-]+)", body).group(1)
    verified = anon_client.post("/verify-email", data={"token": token}, follow_redirects=False)
    assert verified.status_code == 303
    # Confirming the email activates Lite and goes straight to naming the project, never the paid page.
    assert verified.headers["location"] == f"/orgs/{row['org_id']}/lite/projects/new"
    assert account_plan(pg_conn, str(row["org_id"])) == AccountPlan.LITE
    # Confirming also sends the beta welcome, once, as HTML with a plain-text version.
    welcomes = [i for i, m in enumerate(fake_email_sender.sent) if m[1].startswith("Welcome to Ondatrace")]
    assert len(welcomes) == 1
    assert fake_email_sender.sent[welcomes[0]][0] == ["lite-new@example.com"]
    assert "IN BETA" in fake_email_sender.sent[welcomes[0]][2]
    assert "Feedback on this page" in fake_email_sender.html[welcomes[0]]
    replay = anon_client.post("/verify-email", data={"token": token}, follow_redirects=False)
    assert replay.headers["location"].startswith("/verify-email?error=")
    assert sum(m[1].startswith("Welcome to Ondatrace") for m in fake_email_sender.sent) == 1
    # Verification already activated Lite, so Today opens and the activation step is a harmless repeat.
    assert anon_client.get(f"{owner_path}/today", follow_redirects=False).status_code == 200
    activate = anon_client.post(f"{owner_path}/lite/start", follow_redirects=False)
    assert activate.status_code == 303
    assert account_plan(pg_conn, str(row["org_id"])) == AccountPlan.LITE
    project = anon_client.post(
        f"/orgs/{row['org_id']}/lite/projects/new", data={"name": "First Beta Project"},
        follow_redirects=False,
    )
    assert project.status_code == 303 and "/projects/" in project.headers["location"]
    project_path = project.headers["location"]
    old_billing = anon_client.get(f"{owner_path}/billing/setup?blocked=1", follow_redirects=False)
    assert old_billing.headers["location"] == f"{owner_path}/welcome"
    welcome = anon_client.get(f"{owner_path}/welcome").text
    assert "Your free Lite beta account is active" in welcome
    assert "Get started in Claude" not in welcome
    monkeypatch.setattr(settings, "mcp_lite_access_enabled", True)
    monkeypatch.setattr(settings, "app_base_url", "https://lite.example.com")
    walkthrough = anon_client.get(f"{owner_path}/welcome").text
    assert "Get started in Claude" in walkthrough
    assert "https://lite.example.com/mcp" in walkthrough
    assert "custom connector slot" not in walkthrough and "works best with a paid Claude plan" in walkthrough
    assert "uses your Claude limits" in walkthrough
    assert "Open Ondatrace and show me my project." not in walkthrough   # one prompt, the same as Today's
    assert "3. Ask Claude to get you started" in walkthrough and "Leave <strong>Suggest</strong> ticked" in walkthrough
    setup = walkthrough.split('id="connect-claude"', 1)[1].split("<details>", 1)[0]
    assert setup.index("1. Connect Ondatrace in Claude") < setup.index("2. Connect your project tools in Claude")
    assert "required to use Ondatrace from Claude" in setup
    assert "Connect as many tools as you use for project work in Claude." in setup
    assert "<strong>work email</strong>" in setup and "<strong>meeting notes or transcripts</strong>" in setup
    assert "If I don&#39;t have a project there yet, suggest one" in setup and "Don’t save or change anything" not in setup
    for old_copy in ("Start with one tool", "just the Ondatrace connector", "one of my connected tools"):
        assert old_copy not in setup
    assert "can’t find my project or one of my tools" in walkthrough
    settings_page = anon_client.get(f"{owner_path}/settings").text
    assert "<h2>Claude access</h2>" in settings_page
    assert '<a href="/account/assistants">Manage access</a>' in settings_page
    assert '<a href="/account/assistants" class="rail-link">' not in settings_page

    # Use the actual login route, not the session created implicitly during signup.
    assert anon_client.post("/logout", follow_redirects=False).status_code == 303
    signed_out = anon_client.get(project_path, follow_redirects=False)
    assert signed_out.status_code == 303 and signed_out.headers["location"].startswith("/login")
    anon_client.cookies.clear()
    bad_login = anon_client.post("/login", data={
        "email": "lite-new@example.com", "password": "deliberately-incorrect",
    }, follow_redirects=False)
    assert bad_login.status_code == 303 and bad_login.headers["location"].startswith("/login?error=")
    assert anon_client.get(project_path, follow_redirects=False).headers["location"].startswith("/login")
    signed_in = anon_client.post("/login", data={
        "email": "lite-new@example.com", "password": "a-long-password-123", "next": project_path,
    }, follow_redirects=False)
    assert signed_in.status_code == 303
    # A free account is one person: no role question on the way in.
    assert signed_in.headers["location"] == project_path
    reopened = anon_client.get(project_path)
    assert reopened.status_code == 200 and "First Beta Project" in reopened.text

    second = anon_client.post(f"{owner_path}/lite/projects/new", data={"name": "Second Beta Project"},
                              follow_redirects=False)
    assert second.status_code == 303 and second.headers["location"].startswith(f"{owner_path}/lite/projects/new")
    assert "1 of 1 active projects" in anon_client.get(second.headers["location"]).text
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM projects WHERE org_id=%s", (row["org_id"],)
    ).fetchone()["n"] == 1
    assert pg_conn.execute(
        "SELECT stripe_customer_id FROM orgs WHERE id=%s", (row["org_id"],)
    ).fetchone()["stripe_customer_id"] is None


def test_webhook_paid_core_upgrades_lite_then_cancel_downgrades(
    pg_conn, org_id, lite_signup_on, monkeypatch,
):
    from webapp.routes.billing import _reconcile_entitlements
    # Start from an explicitly eligible, non-exempt, unbilled org.
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, "
        "stripe_subscription_id=NULL WHERE id=%s", (org_id,)
    )
    from pmo_agents.billing.lite_store import create_lite_plan
    assert create_lite_plan(pg_conn, org_id)
    monkeypatch.setattr(settings, "stripe_price_agent_small", "price_lite_test_agent_small")
    paid = {"status": "active", "items": {"data": [
        {"price": {"id": "price_lite_test_agent_small"}},
    ]}}
    _reconcile_entitlements(pg_conn, org_id, paid)
    assert account_plan(pg_conn, org_id) == AccountPlan.TEAM
    _reconcile_entitlements(pg_conn, org_id, {**paid, "status": "canceled"})
    assert account_plan(pg_conn, org_id) == AccountPlan.LITE
    assert not pg_conn.execute(
        "SELECT automation_enabled FROM orgs WHERE id=%s", (org_id,)
    ).fetchone()["automation_enabled"]


def test_manual_lite_project_creation_obeys_one_project_cap(
    client, pg_conn, org_id, test_user, lite_signup_on,
):
    from pmo_agents.billing.lite_store import create_lite_plan
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, "
        "stripe_subscription_id=NULL WHERE id=%s", (org_id,)
    )
    assert create_lite_plan(pg_conn, org_id)
    first = client.post(
        f"/orgs/{org_id}/lite/projects/new", data={"name": "Project One"},
        follow_redirects=False,
    )
    assert first.status_code == 303
    assert "/projects/" in first.headers["location"]
    second = client.post(
        f"/orgs/{org_id}/lite/projects/new", data={"name": "Project Two"},
        follow_redirects=False,
    )
    assert second.status_code == 303
    assert "error=" in second.headers["location"]
    projects = pg_conn.execute(
        "SELECT project_name FROM projects WHERE org_id=%s AND status <> 'closed'", (org_id,)
    ).fetchall()
    assert [r["project_name"] for r in projects] == ["Project One"]


def test_canceled_lite_subscription_can_start_fresh_team_checkout(
    client, pg_conn, org_id, test_user, lite_signup_on, fake_stripe_client, monkeypatch,
):
    from pmo_agents.billing.lite_store import create_lite_plan
    monkeypatch.setattr(settings, "stripe_price_agent_small", "price_agent_small")
    fake_stripe_client.add_price("price_agent_small", 4900)
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, "
        "stripe_subscription_id=NULL WHERE id=%s", (org_id,)
    )
    assert create_lite_plan(pg_conn, org_id)
    pg_conn.execute("UPDATE users SET email_verified_at=now() WHERE id=%s", (test_user["id"],))
    pg_conn.execute(
        "UPDATE orgs SET stripe_customer_id='cus_existing', stripe_subscription_id='sub_old' "
        "WHERE id=%s", (org_id,),
    )
    fake_stripe_client.subscriptions["sub_old"] = {
        "id": "sub_old", "status": "active", "items": {"data": []}
    }
    blocked = client.post(f"/orgs/{org_id}/billing/start", data={"tier": "small"}, follow_redirects=False)
    assert blocked.status_code == 303
    assert blocked.headers["location"] == f"/orgs/{org_id}/welcome"
    assert not fake_stripe_client.checkout_sessions

    fake_stripe_client.subscriptions["sub_old"]["status"] = "canceled"
    accepted = client.post(f"/orgs/{org_id}/billing/start", data={"tier": "small"}, follow_redirects=False)
    assert accepted.status_code == 303
    assert accepted.headers["location"].startswith("https://checkout.stripe.example/")
    assert fake_stripe_client.checkout_sessions[-1]["price_ids"] == ["price_agent_small"]


def test_lite_to_team_and_back_via_real_webhook_route_preserves_project(
    client, pg_conn, org_id, test_user, lite_signup_on, fake_stripe_client, monkeypatch,
):
    """Exercise real checkout and signed-in org transitions with a fake Stripe transport."""
    import json
    from pmo_agents.billing.lite_store import create_lite_plan
    from pmo_agents.worker.limits import monthly_budget_usd
    monkeypatch.setattr(settings, "signup_enabled", False)
    monkeypatch.setattr(settings, "stripe_price_agent_small", "price_lite_team_test")
    fake_stripe_client.add_price("price_lite_team_test", 4900)
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, "
        "stripe_subscription_id=NULL WHERE id=%s", (org_id,),
    )
    assert create_lite_plan(pg_conn, org_id)
    pg_conn.execute("UPDATE users SET email_verified_at=now() WHERE id=%s", (test_user["id"],))
    # Project record survives a subscription change; Lite onboarding has no model calls.
    project = client.post(
        f"/orgs/{org_id}/lite/projects/new", data={"name": "Keep This Project"},
        follow_redirects=False,
    )
    assert project.status_code == 303
    pid = project.headers["location"].split("/")[-1]
    limit = client.get(f"/orgs/{org_id}/lite/projects/new")
    assert "1 of 1 active projects" in limit.text
    upgrade = f"/orgs/{org_id}/billing/start"
    assert f'href="{upgrade}"' in limit.text
    assert client.get(upgrade).status_code == 200

    checkout = client.post(
        f"/orgs/{org_id}/billing/start", data={"tier": "small"}, follow_redirects=False,
    )
    assert checkout.status_code == 303
    assert checkout.headers["location"].startswith("https://checkout.stripe.example/")
    subscription_id = fake_stripe_client.checkout_sessions[-1]["subscription_id"]
    # Checkout return cannot upgrade the account. Only Stripe reconciliation can.
    assert account_plan(pg_conn, org_id) == AccountPlan.LITE

    def event(event_id, event_type, obj):
        return client.post(
            "/webhooks/stripe",
            content=json.dumps({"id": event_id, "type": event_type,
                                "data": {"object": obj}}).encode(),
            headers={"stripe-signature": "t=1,v1=fake"},
        )

    completed = event("evt_lite_to_team", "checkout.session.completed",
                      {"client_reference_id": org_id, "subscription": subscription_id})
    assert completed.status_code == 200
    assert account_plan(pg_conn, org_id) == AccountPlan.TEAM
    assert monthly_budget_usd(pg_conn, org_id) == 0.0

    duplicate = event("evt_lite_to_team", "checkout.session.completed",
                      {"client_reference_id": org_id, "subscription": subscription_id})
    assert duplicate.status_code == 200
    assert duplicate.json()["status"] == "already processed"

    canceled = event("evt_team_to_lite", "customer.subscription.deleted",
                     {"id": subscription_id, "status": "canceled", "items": {"data": []}})
    assert canceled.status_code == 200
    assert account_plan(pg_conn, org_id) == AccountPlan.LITE
    assert monthly_budget_usd(pg_conn, org_id) == 0.0
    assert pg_conn.execute(
        "SELECT project_name FROM projects WHERE id=%s AND org_id=%s", (pid, org_id),
    ).fetchone()["project_name"] == "Keep This Project"


def test_lite_start_page_compares_lite_and_team_using_the_real_limits(
    client, pg_conn, org_id, test_user, lite_signup_on, monkeypatch,
):
    monkeypatch.setattr(settings, "mcp_lite_access_enabled", False)
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL WHERE id=%s", (org_id,))
    pg_conn.execute("UPDATE users SET email_verified_at=now() WHERE id=%s", (test_user["id"],))
    page = client.get(f"/orgs/{org_id}/lite/start")
    assert page.status_code == 200
    assert "Lite (free)" in page.text and "Team (paid)" in page.text
    # The free account runs on the person's own Claude; its limit is one person, not which tools they use.
    assert "Your own Claude reads your tools" in page.text
    assert "up to 100 updates a month" in page.text and "One memory shared across your team" in page.text
    assert "$" not in page.text          # no prices are quoted that could drift from Stripe


def test_lite_signup_works_without_a_paid_claude_plan_and_says_it_works_better_with_one(
    anon_client, pg_conn, lite_signup_on, monkeypatch,
):
    monkeypatch.setattr(settings, "signup_enabled", False)
    form = anon_client.get("/signup").text
    assert 'name="paid_claude"' in form and "works best with a paid Claude plan" in form
    assert 'name="paid_claude" value="yes" required' not in form
    response = anon_client.post("/signup", data={
        "email": "no-claude@example.com", "password": "a-long-password-123",
        "team_name": "No Claude", "accept_terms": "yes", "accept_privacy": "yes",
    }, follow_redirects=False)
    assert response.status_code == 303
    assert pg_conn.execute("SELECT 1 FROM users WHERE email=%s", ("no-claude@example.com",)).fetchone() is not None


def test_a_plan_is_not_sold_when_its_stripe_price_differs_from_the_advertised_price(
    client, pg_conn, org_id, test_user, lite_signup_on, fake_stripe_client, monkeypatch,
):
    """The page shows the amount from the code; the charge comes from the configured Stripe Price. A Price ID left
    over from older pricing must not be offered or sent to Checkout."""
    from pmo_agents.billing.lite_store import create_lite_plan
    monkeypatch.setattr(settings, "stripe_price_agent_small", "price_old_79")
    monkeypatch.setattr(settings, "stripe_price_agent_medium", "price_new_99")
    monkeypatch.setattr(settings, "stripe_price_solo", "", raising=False)
    monthly = {"interval": "month", "interval_count": 1}
    fake_stripe_client.prices["price_old_79"] = {"unit_amount": 7900, "currency": "usd", "recurring": monthly}
    fake_stripe_client.prices["price_new_99"] = {"unit_amount": 9900, "currency": "usd", "recurring": monthly}
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL "
                    "WHERE id=%s", (org_id,))
    assert create_lite_plan(pg_conn, org_id)
    pg_conn.execute("UPDATE users SET email_verified_at=now() WHERE id=%s", (test_user["id"],))

    page = client.get(f"/orgs/{org_id}/billing/start").text
    assert "$99 a month" in page and "$49 a month" not in page
    refused = client.post(f"/orgs/{org_id}/billing/start", data={"tier": "small"}, follow_redirects=False)
    assert refused.status_code == 303 and "billing/start?error=" in refused.headers["location"]
    assert not fake_stripe_client.checkout_sessions
    sold = client.post(f"/orgs/{org_id}/billing/start", data={"tier": "medium"}, follow_redirects=False)
    assert sold.headers["location"].startswith("https://checkout.stripe.example/")

    # Nothing sellable: the page says so instead of offering a plan.
    fake_stripe_client.prices["price_new_99"]["unit_amount"] = 29900
    page = client.get(f"/orgs/{org_id}/billing/start").text
    assert "not open for sign-up yet" in page and "Continue to checkout" not in page


@pytest.mark.parametrize("choice, price_id, usd", [("small", "price_team", 49), ("solo", "price_solo", 19)])
def test_checkout_waits_for_a_verified_price_and_recovers_when_lookup_works(
    client, pg_conn, org_id, test_user, lite_signup_on, fake_stripe_client, monkeypatch, choice, price_id, usd,
):
    from pmo_agents.billing.lite_store import account_plan, create_lite_plan
    from pmo_agents.billing.lite_policy import AccountPlan

    monkeypatch.setattr(settings, "stripe_price_agent_small", price_id if choice == "small" else "")
    monkeypatch.setattr(settings, "stripe_price_agent_medium", "")
    monkeypatch.setattr(settings, "stripe_price_solo", price_id if choice == "solo" else "")
    fake_stripe_client.add_price(price_id, usd * 100)
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL "
                    "WHERE id=%s", (org_id,))
    assert create_lite_plan(pg_conn, org_id)
    pg_conn.execute("UPDATE users SET email_verified_at=now() WHERE id=%s", (test_user["id"],))

    def unavailable(_price_id):
        raise TimeoutError("Synthetic price lookup timeout")

    with monkeypatch.context() as outage:
        outage.setattr(fake_stripe_client, "get_price", unavailable)
        page = client.get(f"/orgs/{org_id}/billing/start").text
        assert "Continue to checkout" not in page
        refused = client.post(f"/orgs/{org_id}/billing/start", data={"tier": choice}, follow_redirects=False)
        assert refused.status_code == 303 and "error=" in refused.headers["location"]
        assert fake_stripe_client.checkout_sessions == []
        assert fake_stripe_client.customers == {}
        assert account_plan(pg_conn, org_id) == AccountPlan.LITE
    recovered = client.post(f"/orgs/{org_id}/billing/start", data={"tier": choice}, follow_redirects=False)
    assert recovered.headers["location"].startswith("https://checkout.stripe.example/")
    assert fake_stripe_client.checkout_sessions[-1]["price_ids"] == [price_id]
