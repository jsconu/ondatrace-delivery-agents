"""Design partners: a free account gets Team, free, for a fixed term (pmo_agents/billing/design_partner.py)."""

from datetime import datetime, timedelta, timezone

import pytest

from pmo_agents.billing import design_partner
from pmo_agents.billing.lite_policy import AccountPlan
from pmo_agents.billing.lite_store import account_plan, create_lite_plan
from pmo_agents.billing.plans import CORE_AGENTS
from tests.webapp.test_admin_analytics_routes import operator_client  # noqa: F401 -- the operator fixture


@pytest.fixture
def free_org(pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, is_pilot=false, stripe_customer_id=NULL, "
                    "stripe_subscription_id=NULL, invoice_subscription_id=NULL WHERE id=%s", (org_id,))
    assert create_lite_plan(pg_conn, org_id)
    return org_id


def _org(pg_conn, org_id):
    return pg_conn.execute("SELECT plan_tier, automation_enabled FROM orgs WHERE id=%s", (org_id,)).fetchone()


def _agents_on(pg_conn, org_id):
    return {r["agent_name"] for r in pg_conn.execute(
        "SELECT agent_name FROM org_entitlements WHERE org_id=%s AND enabled", (org_id,)).fetchall()}


def test_a_term_gives_team_and_ends_back_on_the_free_plan_with_nothing_removed(pg_conn, free_org, test_user):
    from webapp.org_access import check_billing_gate
    from pmo_agents.analytics import owner_dashboard
    now = datetime(2026, 11, 16, tzinfo=timezone.utc)
    pg_conn.execute("INSERT INTO projects(org_id,project_name,status) VALUES(%s,'Kept','finalized')", (free_org,))
    term = design_partner.start(pg_conn, free_org, now=now)

    assert term.ends_at == now + timedelta(days=90) and design_partner.is_active(pg_conn, free_org)
    assert account_plan(pg_conn, free_org) == AccountPlan.TEAM
    assert _org(pg_conn, free_org) == {"plan_tier": "small", "automation_enabled": True}
    assert CORE_AGENTS <= _agents_on(pg_conn, free_org)
    # No card on file, and the account is still let in.
    assert check_billing_gate(pg_conn, free_org, f"/orgs/{free_org}/today", False) is None
    statuses = {s["key"]: s["count"] for s in owner_dashboard.totals(pg_conn)["account_statuses"]}
    assert statuses["design_partner"] == 1

    assert design_partner.end_due(pg_conn, now=now + timedelta(days=89)) == 0
    assert design_partner.end_due(pg_conn, now=now + timedelta(days=90)) == 1
    assert account_plan(pg_conn, free_org) == AccountPlan.LITE and not design_partner.is_active(pg_conn, free_org)
    assert _org(pg_conn, free_org) == {"plan_tier": None, "automation_enabled": False}
    assert not (CORE_AGENTS & _agents_on(pg_conn, free_org))
    assert pg_conn.execute("SELECT count(*) AS n FROM projects WHERE org_id=%s", (free_org,)).fetchone()["n"] == 1
    assert pg_conn.execute("SELECT count(*) AS n FROM user_orgs WHERE org_id=%s", (free_org,)).fetchone()["n"] == 1
    assert check_billing_gate(pg_conn, free_org, f"/orgs/{free_org}/today", False) is None  # free plan again


def test_one_term_per_account_and_only_for_free_accounts(pg_conn, free_org, org_id):
    design_partner.start(pg_conn, free_org)
    with pytest.raises(design_partner.NotEligible, match="already had"):
        design_partner.start(pg_conn, free_org)
    assert design_partner.end(pg_conn, free_org) is True and design_partner.end(pg_conn, free_org) is False
    with pytest.raises(design_partner.NotEligible, match="already had"):
        design_partner.start(pg_conn, free_org)


@pytest.mark.parametrize("setup, words", [
    ("UPDATE org_account_plans SET plan='solo' WHERE org_id=%s", "Solo"),
    ("UPDATE org_account_plans SET plan='team' WHERE org_id=%s", "already has Team"),
    ("DELETE FROM org_account_plans WHERE org_id=%s", "not finished setting up"),
    ("UPDATE orgs SET billing_exempt=true WHERE id=%s", "full access"),
])
def test_accounts_that_cannot_be_design_partners(pg_conn, free_org, setup, words):
    pg_conn.execute(setup, (free_org,))
    with pytest.raises(design_partner.NotEligible, match=words):
        design_partner.start(pg_conn, free_org)
    assert design_partner.term(pg_conn, free_org) is None


def test_the_places_run_out(pg_conn, free_org, monkeypatch):
    monkeypatch.setattr(design_partner, "PLACES", design_partner.places_taken(pg_conn))
    with pytest.raises(design_partner.NotEligible, match="places are taken"):
        design_partner.start(pg_conn, free_org)


def test_an_old_cancelled_subscription_takes_nothing_from_a_running_term(pg_conn, free_org):
    from webapp.routes.billing import _reconcile_entitlements
    design_partner.start(pg_conn, free_org)
    _reconcile_entitlements(pg_conn, free_org, {"status": "canceled", "items": {"data": []}})
    assert account_plan(pg_conn, free_org) == AccountPlan.TEAM and design_partner.is_active(pg_conn, free_org)
    assert CORE_AGENTS <= _agents_on(pg_conn, free_org)


def test_a_partner_who_subscribes_becomes_a_paying_account(pg_conn, free_org, monkeypatch):
    from pmo_agents.config import settings
    from webapp.routes.billing import _reconcile_entitlements
    monkeypatch.setattr(settings, "stripe_price_agent_small", "price_team_test", raising=False)
    design_partner.start(pg_conn, free_org)
    _reconcile_entitlements(pg_conn, free_org, {
        "status": "active", "items": {"data": [{"price": {"id": "price_team_test"}}]}})
    current = design_partner.term(pg_conn, free_org)
    assert current.ended_at is not None                       # the term is over
    assert account_plan(pg_conn, free_org) == AccountPlan.TEAM  # and nothing was taken away
    assert design_partner.end_due(pg_conn, now=current.ends_at + timedelta(days=1)) == 0
    assert account_plan(pg_conn, free_org) == AccountPlan.TEAM


def test_the_operator_starts_and_ends_a_term_from_the_account_page(operator_client, pg_conn, free_org):
    page = operator_client.get(f"/admin/customers/accounts/{free_org}")
    assert page.status_code == 200 and "Not a design partner" in page.text and "of 10 places" in page.text
    started = operator_client.post(f"/admin/customers/accounts/{free_org}/design-partner/start", follow_redirects=False)
    assert started.status_code == 303 and design_partner.is_active(pg_conn, free_org)
    page = operator_client.get(f"/admin/customers/accounts/{free_org}")
    assert "Running" in page.text and "End the term now" in page.text
    again = operator_client.post(f"/admin/customers/accounts/{free_org}/design-partner/start", follow_redirects=False)
    assert "already" in again.headers["location"]
    operator_client.post(f"/admin/customers/accounts/{free_org}/design-partner/end", follow_redirects=False)
    assert not design_partner.is_active(pg_conn, free_org)
    assert "Finished" in operator_client.get(f"/admin/customers/accounts/{free_org}").text


def test_only_an_operator_can_start_a_term(client, pg_conn, free_org):
    assert client.post(f"/admin/customers/accounts/{free_org}/design-partner/start").status_code == 403
    assert design_partner.term(pg_conn, free_org) is None


def test_the_partner_sees_the_end_date_and_what_happens_then(client, pg_conn, free_org):
    design_partner.start(pg_conn, free_org, now=datetime(2026, 11, 16, tzinfo=timezone.utc))
    page = client.get(f"/orgs/{free_org}/settings")
    assert page.status_code == 200
    assert "Design partner" in page.text and "February 14, 2027" in page.text and "Nothing is deleted" in page.text


def test_the_worker_reminds_verified_owners_in_the_final_week_once(pg_conn, free_org, test_user):
    from pmo_agents.worker.jobs import JobContext, _design_partner_reminder_scopes, _run_design_partner_reminder
    from tests.fixtures.email_fixtures import FakeEmailSender

    now = datetime.now(timezone.utc)
    pg_conn.execute("UPDATE users SET email_verified_at=%s WHERE id=%s", (now, test_user["id"]))
    term = design_partner.start(pg_conn, free_org, now=now - timedelta(days=83))
    sender = FakeEmailSender()
    assert free_org not in design_partner.reminder_orgs(pg_conn, now=now - timedelta(days=1))
    scope, = [s for s in _design_partner_reminder_scopes(pg_conn) if s.org_id == free_org]
    result = _run_design_partner_reminder(pg_conn, scope, JobContext(clock=lambda: now, email_sender=sender))
    assert result == {"sent": True}
    assert design_partner.send_expiry_reminder(pg_conn, free_org, sender, now=now) is False
    assert free_org not in design_partner.reminder_orgs(pg_conn, now=now)
    recipients, subject, body = sender.sent[0]
    assert len(sender.sent) == 1 and recipients == [test_user["email"]]
    assert "ends soon" in subject and term.ends_at.strftime("%B %d, %Y") in body
    assert "saved projects and notes are kept" in body


def test_a_reminder_waits_for_a_verified_owner_and_retries_a_rejected_email(pg_conn, free_org, test_user, monkeypatch):
    from tests.fixtures.email_fixtures import FakeEmailSender

    now = datetime.now(timezone.utc)
    design_partner.start(pg_conn, free_org, now=now - timedelta(days=84))
    sender = FakeEmailSender()
    with pytest.raises(RuntimeError, match="verified account owner"):
        design_partner.send_expiry_reminder(pg_conn, free_org, sender, now=now)
    assert sender.sent == []
    pg_conn.execute("UPDATE users SET email_verified_at=%s WHERE id=%s", (now, test_user["id"]))
    with monkeypatch.context() as delivery:
        delivery.setattr(sender, "send", lambda *args: False)
        with pytest.raises(RuntimeError, match="not accepted"):
            design_partner.send_expiry_reminder(pg_conn, free_org, sender, now=now)
    assert free_org in design_partner.reminder_orgs(pg_conn, now=now)
    assert design_partner.send_expiry_reminder(pg_conn, free_org, sender, now=now)
    assert len(sender.sent) == 1


@pytest.mark.parametrize("finish", ["ended", "subscribed", "expired"])
def test_a_stale_reminder_scope_cannot_send_after_the_term_is_over(pg_conn, free_org, test_user, finish):
    from tests.fixtures.email_fixtures import FakeEmailSender

    now = datetime.now(timezone.utc)
    pg_conn.execute("UPDATE users SET email_verified_at=%s WHERE id=%s", (now, test_user["id"]))
    term = design_partner.start(pg_conn, free_org, now=now - timedelta(days=84))
    assert free_org in design_partner.reminder_orgs(pg_conn, now=now)
    if finish == "ended":
        design_partner.end(pg_conn, free_org, now=now)
    elif finish == "subscribed":
        design_partner.paid_plan_took_over(pg_conn, free_org, now=now)
    else:
        now = term.ends_at
    sender = FakeEmailSender()
    assert not design_partner.send_expiry_reminder(pg_conn, free_org, sender, now=now)
    assert sender.sent == []
