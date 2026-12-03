"""Edge cases of moving between Lite and Team: unpaid states, replayed events and downgrades."""
import json

import pytest

from pmo_agents.billing.lite_policy import AccountPlan
from pmo_agents.billing.lite_store import account_plan, create_lite_plan
from pmo_agents.config import settings
from pmo_agents.worker.limits import monthly_budget_usd
from tests.fixtures.portfolio_fixtures import seed_project

PRICE = "price_lite_transition_test"


@pytest.fixture
def lite_org(pg_conn, org_id, monkeypatch, fake_stripe_client):
    monkeypatch.setattr(settings, "signup_lite_enabled", True)
    monkeypatch.setattr(settings, "stripe_price_agent_small", PRICE)
    fake_stripe_client.add_price(PRICE, 4900)
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL WHERE id=%s", (org_id,))
    assert create_lite_plan(pg_conn, org_id)
    return org_id


def sub(status):
    return {"status": status, "items": {"data": [{"price": {"id": PRICE}}]}}


@pytest.mark.parametrize("status", ["incomplete", "incomplete_expired", "unpaid", "canceled", "paused"])
def test_an_unpaid_subscription_never_leaves_lite(pg_conn, lite_org, status):
    from webapp.routes.billing import _reconcile_entitlements
    _reconcile_entitlements(pg_conn, lite_org, sub(status))
    assert account_plan(pg_conn, lite_org) == AccountPlan.LITE
    assert monthly_budget_usd(pg_conn, lite_org) == 0
    assert not pg_conn.execute("SELECT automation_enabled FROM orgs WHERE id=%s", (lite_org,)).fetchone()["automation_enabled"]


def test_replaying_the_same_reconciliation_changes_nothing(pg_conn, lite_org):
    from webapp.routes.billing import _reconcile_entitlements
    _reconcile_entitlements(pg_conn, lite_org, sub("active"))
    first = (account_plan(pg_conn, lite_org), monthly_budget_usd(pg_conn, lite_org))
    _reconcile_entitlements(pg_conn, lite_org, sub("active"))
    assert (account_plan(pg_conn, lite_org), monthly_budget_usd(pg_conn, lite_org)) == first
    assert first[0] == AccountPlan.TEAM


def test_a_replayed_webhook_event_is_harmless(client, pg_conn, lite_org, fake_stripe_client):
    fake_stripe_client.subscriptions["sub_replay"] = sub("active")
    body = json.dumps({"id": "evt_replay", "type": "checkout.session.completed", "data": {"object": {
        "client_reference_id": lite_org, "subscription": "sub_replay"}}}).encode()
    for _ in range(2):
        assert client.post("/webhooks/stripe", content=body, headers={"stripe-signature": "t=1,v1=fake"}).status_code == 200
    assert account_plan(pg_conn, lite_org) == AccountPlan.TEAM


def test_downgrade_keeps_extra_projects_but_blocks_new_ones(client, pg_conn, lite_org, test_user):
    from webapp.routes.billing import _reconcile_entitlements
    _reconcile_entitlements(pg_conn, lite_org, sub("active"))
    keep = [seed_project(pg_conn, lite_org, "Alpha"), seed_project(pg_conn, lite_org, "Beta")]
    _reconcile_entitlements(pg_conn, lite_org, sub("canceled"))
    assert account_plan(pg_conn, lite_org) == AccountPlan.LITE
    count = lambda: pg_conn.execute("SELECT count(*) AS n FROM projects WHERE org_id=%s", (lite_org,)).fetchone()["n"]
    assert count() == len(keep)                      # nothing is deleted
    blocked = client.post(f"/orgs/{lite_org}/lite/projects/new", data={"name": "Gamma"}, follow_redirects=False)
    assert "error=" in blocked.headers["location"] and count() == len(keep)


def _event(client, event_id, event_type, obj):
    body = json.dumps({"id": event_id, "type": event_type, "data": {"object": obj}}).encode()
    return client.post("/webhooks/stripe", content=body, headers={"stripe-signature": "t=1,v1=fake"})


def test_the_checkout_return_address_alone_unlocks_nothing(client, pg_conn, lite_org):
    """Anyone can type ?checkout=done. It changes the wording, never the plan."""
    page = client.get(f"/orgs/{lite_org}/welcome?checkout=done")
    assert page.status_code == 200
    assert "confirming your payment" in page.text
    assert "Your team plan is on" not in page.text
    assert account_plan(pg_conn, lite_org) == AccountPlan.LITE
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM org_entitlements WHERE org_id=%s AND enabled", (lite_org,)
    ).fetchone()["n"] == 0
    # Without the marker the ordinary Lite welcome shows.
    assert "Your free Lite beta account is active" in client.get(f"/orgs/{lite_org}/welcome").text


def test_after_the_webhook_the_return_page_says_team_is_on_and_no_reconnect(
    client, pg_conn, lite_org, fake_stripe_client,
):
    fake_stripe_client.subscriptions["sub_paid"] = sub("active")
    # Starting checkout is what records the Stripe customer on the organization.
    pg_conn.execute("UPDATE orgs SET stripe_customer_id='cus_paid' WHERE id=%s", (lite_org,))
    assert _event(client, "evt_paid", "checkout.session.completed",
                  {"client_reference_id": lite_org, "subscription": "sub_paid"}).status_code == 200
    page = client.get(f"/orgs/{lite_org}/welcome?checkout=done").text
    assert "Your team plan is on" in page
    assert "You don't need to reconnect" in page
    assert "confirming your payment" not in page


def test_a_delayed_payment_upgrades_only_when_it_succeeds(client, pg_conn, lite_org, fake_stripe_client):
    """Bank-debit style: Checkout completes while the subscription is still incomplete."""
    fake_stripe_client.subscriptions["sub_slow"] = sub("incomplete")
    session = {"client_reference_id": lite_org, "subscription": "sub_slow", "payment_status": "unpaid"}
    assert _event(client, "evt_slow_1", "checkout.session.completed", session).status_code == 200
    assert account_plan(pg_conn, lite_org) == AccountPlan.LITE
    assert monthly_budget_usd(pg_conn, lite_org) == 0

    fake_stripe_client.subscriptions["sub_slow"]["status"] = "active"
    assert _event(client, "evt_slow_2", "checkout.session.async_payment_succeeded", session).status_code == 200
    assert account_plan(pg_conn, lite_org) == AccountPlan.TEAM
    assert monthly_budget_usd(pg_conn, lite_org) == 0  # no plan funds model calls


def test_a_delayed_payment_that_fails_leaves_lite_alone(client, pg_conn, lite_org, fake_stripe_client):
    fake_stripe_client.subscriptions["sub_fail"] = sub("incomplete")
    session = {"client_reference_id": lite_org, "subscription": "sub_fail", "payment_status": "unpaid"}
    assert _event(client, "evt_fail_1", "checkout.session.completed", session).status_code == 200
    assert _event(client, "evt_fail_2", "checkout.session.async_payment_failed", session).status_code == 200
    fake_stripe_client.subscriptions["sub_fail"]["status"] = "incomplete_expired"
    assert _event(client, "evt_fail_3", "customer.subscription.updated",
                  {"id": "sub_fail", **sub("incomplete_expired")}).status_code == 200
    assert account_plan(pg_conn, lite_org) == AccountPlan.LITE
    assert monthly_budget_usd(pg_conn, lite_org) == 0


def test_a_failed_renewal_keeps_team_while_stripe_retries_then_drops_to_lite(
    client, pg_conn, lite_org, fake_stripe_client,
):
    fake_stripe_client.subscriptions["sub_renew"] = sub("active")
    _event(client, "evt_renew_1", "checkout.session.completed",
           {"client_reference_id": lite_org, "subscription": "sub_renew"})
    assert account_plan(pg_conn, lite_org) == AccountPlan.TEAM
    _event(client, "evt_renew_2", "customer.subscription.updated", {"id": "sub_renew", **sub("past_due")})
    assert account_plan(pg_conn, lite_org) == AccountPlan.TEAM       # Stripe is still retrying the card
    _event(client, "evt_renew_3", "customer.subscription.updated", {"id": "sub_renew", **sub("unpaid")})
    assert account_plan(pg_conn, lite_org) == AccountPlan.LITE       # Stripe gave up
    assert monthly_budget_usd(pg_conn, lite_org) == 0


def test_last_months_evidence_count_does_not_use_up_this_month(pg_conn, lite_org):
    from pmo_agents.billing.lite_policy import DEFAULT_LITE_LIMITS, LiteCapability
    from pmo_agents.billing.lite_store import check_lite_write
    cap = DEFAULT_LITE_LIMITS.max_private_evidence_per_month
    pg_conn.execute(
        "INSERT INTO lite_evidence_monthly_usage (org_id, month_start, submission_count) "
        "VALUES (%s, (date_trunc('month', now()) - interval '1 month')::date, %s)", (lite_org, cap),
    )
    assert check_lite_write(pg_conn, lite_org, LiteCapability.PRIVATE_EVIDENCE).allowed
    pg_conn.execute(
        "INSERT INTO lite_evidence_monthly_usage (org_id, month_start, submission_count) "
        "VALUES (%s, date_trunc('month', now())::date, %s)", (lite_org, cap),
    )
    full = check_lite_write(pg_conn, lite_org, LiteCapability.PRIVATE_EVIDENCE)
    assert not full.allowed and full.upgrade_required


def test_at_the_project_limit_the_page_offers_the_project_and_team_instead_of_a_form(
    client, pg_conn, lite_org, test_user,
):
    assert "Create your first project" in client.get(f"/orgs/{lite_org}/lite/projects/new").text
    seed_project(pg_conn, lite_org, "Only One")
    page = client.get(f"/orgs/{lite_org}/lite/projects/new?error=Lite%20includes%20one%20active%20project.").text
    assert "You already have your Lite project" in page
    assert page.count("Lite includes one active project") == 1      # said once, not twice
    assert 'name="name"' not in page
    assert f'href="/orgs/{lite_org}/billing/start"' in page


def test_a_downgraded_account_is_not_told_to_create_its_first_project(client, pg_conn, lite_org, test_user):
    assert "Create your first project" in client.get(f"/orgs/{lite_org}/welcome").text
    seed_project(pg_conn, lite_org, "Kept From Team")
    welcome = client.get(f"/orgs/{lite_org}/welcome").text
    assert "Create your first project" not in welcome
    assert "Manage your project in Ondatrace" in welcome
    pg_conn.execute("UPDATE projects SET status='closed' WHERE org_id=%s", (lite_org,))
    form = client.get(f"/orgs/{lite_org}/lite/projects/new").text
    assert "Create your first project" not in form and "Create a project" in form


def _automation_on(pg_conn, org_id):
    return pg_conn.execute("SELECT automation_enabled FROM orgs WHERE id=%s", (org_id,)).fetchone()["automation_enabled"]


def test_activating_lite_switches_scheduled_checks_off_and_the_owner_cannot_switch_them_on(
    client, pg_conn, org_id, test_user, monkeypatch,
):
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL, "
                    "automation_enabled=true WHERE id=%s", (org_id,))     # the default for a new organization
    assert create_lite_plan(pg_conn, org_id)
    assert not _automation_on(pg_conn, org_id)
    refused = client.post(f"/orgs/{org_id}/automation/toggle", data={"enabled": "true"}, follow_redirects=False)
    assert refused.status_code == 404      # the page is not on the free plan at all
    assert not _automation_on(pg_conn, org_id)


def test_upgrading_turns_scheduled_checks_on_once_and_respects_a_later_off(pg_conn, lite_org):
    from webapp.routes.billing import _reconcile_entitlements
    assert not _automation_on(pg_conn, lite_org)
    _reconcile_entitlements(pg_conn, lite_org, sub("active"))
    assert _automation_on(pg_conn, lite_org)
    pg_conn.execute("UPDATE orgs SET automation_enabled=false WHERE id=%s", (lite_org,))   # the owner's choice
    _reconcile_entitlements(pg_conn, lite_org, sub("active"))                             # a renewal
    assert not _automation_on(pg_conn, lite_org)


def test_a_lite_project_page_does_not_promise_morning_checks_or_offer_a_scan(client, pg_conn, lite_org, test_user):
    project = seed_project(pg_conn, lite_org, "Lite Project")
    page = client.get(f"/orgs/{lite_org}/projects/{project}")
    assert page.status_code == 200
    assert "when you ask" in page.text
    assert "checks status and risks every morning when something has changed" not in page.text
    assert f"/projects/{project}/run-scan" not in page.text


def test_the_free_trial_is_given_once_per_account(client, pg_conn, lite_org, test_user, fake_stripe_client):
    pg_conn.execute("UPDATE users SET email_verified_at=now() WHERE id=%s", (test_user["id"],))
    first_page = client.get(f"/orgs/{lite_org}/billing/start").text
    assert "Start your free trial" in first_page and f"{settings.signup_trial_days} days free" in first_page
    client.post(f"/orgs/{lite_org}/billing/start", data={"tier": "small"}, follow_redirects=False)
    first = fake_stripe_client.checkout_sessions[-1]
    assert first["trial_period_days"] == settings.signup_trial_days

    # Stripe confirms it, then the owner cancels: the account is back on Lite.
    _event(client, "evt_trial_1", "checkout.session.completed",
           {"client_reference_id": lite_org, "subscription": first["subscription_id"]})
    fake_stripe_client.subscriptions[first["subscription_id"]]["status"] = "canceled"
    _event(client, "evt_trial_2", "customer.subscription.deleted",
           {"id": first["subscription_id"], "status": "canceled", "items": {"data": []}})
    assert account_plan(pg_conn, lite_org) == AccountPlan.LITE

    again_page = client.get(f"/orgs/{lite_org}/billing/start").text
    assert "days free" not in again_page and "already had its free trial" in again_page
    client.post(f"/orgs/{lite_org}/billing/start", data={"tier": "small"}, follow_redirects=False)
    second = fake_stripe_client.checkout_sessions[-1]
    assert second["id"] != first["id"] and second["trial_period_days"] is None


def test_a_cancelled_checkout_message_shows_once(client, pg_conn, lite_org, test_user):
    pg_conn.execute("UPDATE users SET email_verified_at=now() WHERE id=%s", (test_user["id"],))
    page = client.get(f"/orgs/{lite_org}/billing/start?error=Checkout%20was%20cancelled.").text
    assert page.count("Checkout was cancelled.") == 1

def test_web_lite_explains_seat_and_monitoring_limits_without_promising_claude(
    client, pg_conn, lite_org, test_user, monkeypatch,
):
    monkeypatch.setattr(settings, "signup_enabled", False)
    monkeypatch.setattr(settings, "mcp_lite_access_enabled", False)
    # Team pages are not on the free plan: the address answers with a page that says so, not a team screen.
    for path in ("members", "automation", "usage", "portfolio", "memory", "activity", "meetings"):
        page = client.get(f"/orgs/{lite_org}/{path}")
        assert page.status_code == 404, path
        assert "This isn't part of the free plan" in page.text, path
    invite = client.post(f"/orgs/{lite_org}/members/invite", data={"email": "x@example.com"}, follow_redirects=False)
    assert invite.status_code == 404
    welcome = client.get(f"/orgs/{lite_org}/welcome")
    assert "0 of 1 active projects" in welcome.text
    assert "submit observations" not in welcome.text


SOLO_PRICE = "price_solo_transition_test"


def _sub_with(price, status="active"):
    return {"status": status, "items": {"data": [{"price": {"id": price}}]}}


def test_a_solo_subscription_lifts_the_project_cap_without_team_features(pg_conn, lite_org, monkeypatch):
    from pmo_agents.billing.lite_policy import LiteCapability
    from pmo_agents.billing.lite_store import check_lite_write
    from pmo_agents.plan import plan_for
    from webapp.routes.billing import _reconcile_entitlements
    monkeypatch.setattr(settings, "stripe_price_solo", SOLO_PRICE)
    seed_project(pg_conn, lite_org, "First")
    assert not check_lite_write(pg_conn, lite_org, LiteCapability.CREATE_PROJECT).allowed
    _reconcile_entitlements(pg_conn, lite_org, _sub_with(SOLO_PRICE))
    assert account_plan(pg_conn, lite_org) == AccountPlan.SOLO
    assert check_lite_write(pg_conn, lite_org, LiteCapability.CREATE_PROJECT).allowed
    plan = plan_for(pg_conn, lite_org)
    assert plan.is_free and plan.is_solo and not plan.allows("team_admin")
    assert monthly_budget_usd(pg_conn, lite_org) == 0
    assert not pg_conn.execute("SELECT automation_enabled FROM orgs WHERE id=%s", (lite_org,)).fetchone()["automation_enabled"]


def test_cancelling_solo_keeps_every_project_and_closes_none(pg_conn, lite_org, monkeypatch):
    from webapp.routes.billing import _reconcile_entitlements
    monkeypatch.setattr(settings, "stripe_price_solo", SOLO_PRICE)
    _reconcile_entitlements(pg_conn, lite_org, _sub_with(SOLO_PRICE))
    for name in ("One", "Two", "Three"):
        seed_project(pg_conn, lite_org, name)
    _reconcile_entitlements(pg_conn, lite_org, _sub_with(SOLO_PRICE, "canceled"))
    assert account_plan(pg_conn, lite_org) == AccountPlan.LITE
    assert pg_conn.execute("SELECT count(*) AS n FROM projects WHERE org_id=%s AND status <> 'closed'",
                           (lite_org,)).fetchone()["n"] == 3


def test_solo_with_a_team_price_is_team(pg_conn, lite_org, monkeypatch):
    from webapp.routes.billing import _reconcile_entitlements
    monkeypatch.setattr(settings, "stripe_price_solo", SOLO_PRICE)
    _reconcile_entitlements(pg_conn, lite_org, {"status": "active", "items": {"data": [
        {"price": {"id": SOLO_PRICE}}, {"price": {"id": PRICE}}]}})
    assert account_plan(pg_conn, lite_org) == AccountPlan.TEAM
