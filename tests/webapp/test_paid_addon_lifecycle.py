"""Exercise checkout/webhooks/access together, including globally unpaused features."""

import json

import pytest

from pmo_agents import pilot_scope
from pmo_agents.config import settings
from pmo_agents.entitlements import EntitlementError, grant_entitlement, revoke_entitlement
from pmo_agents.industry_watch.agent import run_industry_watch
from pmo_agents.worker import jobs
from pmo_agents.worker.runner import Scope


def _event(client, event_id, kind, obj):
    response = client.post("/webhooks/stripe", content=json.dumps({
        "id": event_id, "type": kind, "data": {"object": obj},
    }), headers={"stripe-signature": "test-signature"})
    assert response.status_code == 200
    return response


def _core_on(pg_conn, org_id):
    from pmo_agents.billing.plans import CORE_AGENTS
    return {r["agent_name"] for r in pg_conn.execute(
        "SELECT agent_name FROM org_entitlements WHERE org_id=%s AND enabled", (org_id,)).fetchall()} >= set(CORE_AGENTS)


def test_checkout_activation_failed_payment_and_cancellation(
    client, pg_conn, org_id, test_user, fake_stripe_client, monkeypatch,
):
    """The add-ons are no longer sold, so the paid lifecycle is the Team plan alone. Asking for an add-on at
    checkout adds nothing to the order."""
    monkeypatch.setattr(settings, "stripe_price_agent_small", "price_agent")
    fake_stripe_client.add_price("price_agent", 4900)
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id='cus_buyer' WHERE id=%s", (org_id,))
    pg_conn.execute("UPDATE users SET email_verified_at=now() WHERE id=%s", (test_user["id"],))

    checkout = client.post(f"/orgs/{org_id}/billing/start", data={
        "tier": "small", "addon": ["coaching", "industry_watch"],
    }, follow_redirects=False)
    assert checkout.status_code == 303
    session = fake_stripe_client.checkout_sessions[-1]
    assert session["price_ids"] == ["price_agent"]
    assert session["trial_period_days"] == 30
    subscription = fake_stripe_client.subscriptions[session["subscription_id"]]

    # Creating checkout and visiting its success page cannot unlock anything.
    assert client.get(f"/orgs/{org_id}/welcome").status_code == 200
    assert not _core_on(pg_conn, org_id)

    _event(client, "evt_complete", "checkout.session.completed", {
        "client_reference_id": org_id, "subscription": subscription["id"],
    })
    assert _core_on(pg_conn, org_id)
    assert not pilot_scope.available("coaching", pg_conn, org_id)  # add-ons are not part of the plan

    subscription["status"] = "active"
    _event(client, "evt_active", "customer.subscription.updated", subscription)
    assert _core_on(pg_conn, org_id)

    # Stripe retries a past-due payment; an unpaid subscription loses its access.
    subscription["status"] = "past_due"
    _event(client, "evt_past_due", "customer.subscription.updated", subscription)
    assert _core_on(pg_conn, org_id)
    subscription["status"] = "unpaid"
    _event(client, "evt_unpaid", "customer.subscription.updated", subscription)
    assert not _core_on(pg_conn, org_id)

    subscription["status"] = "active"
    _event(client, "evt_recovered", "invoice.paid", {"subscription": subscription["id"]})
    assert _core_on(pg_conn, org_id)
    subscription["status"] = "canceled"
    _event(client, "evt_canceled", "customer.subscription.deleted", subscription)
    assert pg_conn.execute("SELECT count(*) AS n FROM org_entitlements WHERE org_id=%s AND enabled", (org_id,)).fetchone()["n"] == 0
    replay = _event(client, "evt_canceled", "customer.subscription.deleted", subscription)
    assert replay.json()["status"] == "already processed"


@pytest.mark.parametrize("paused", [[], ["industry_watch"]])
def test_unpaid_organizations_never_enter_industry_jobs(monkeypatch, paused):
    monkeypatch.setattr(settings, "pilot_paused_features", paused)
    monkeypatch.setattr(jobs, "_industry_watch_scopes", lambda conn: [Scope("a", "a"), Scope("b", "b")])
    monkeypatch.setattr(jobs, "_requested_industry_watch_scopes", lambda conn: [Scope("a", "a"), Scope("b", "b")])
    monkeypatch.setattr(pilot_scope, "org_has_addon", lambda conn, org, feature: org == "b")
    specs = [s for s in jobs.build_catalog() if s.name in {"industry_watch", "industry_watch_requested"}]
    assert len(specs) == 2
    for spec in specs:
        assert [s.org_id for s in spec.list_scopes(None)] == ["b"]


def test_revoked_industry_access_stops_an_already_selected_job(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "industry_watch")
    revoke_entitlement(pg_conn, org_id, "industry_watch")
    with pytest.raises(EntitlementError):
        run_industry_watch(pg_conn, org_id)
