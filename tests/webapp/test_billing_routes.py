import json
import re

import pytest

from tests.fixtures.billing_fixtures import seed_agent_billing_plan


@pytest.fixture
def paying_org(pg_conn, org_id):
    """The test org defaults to a pilot (tests/conftest.py), whose billing pages only say it's billed
    by invoice. Checkout and subscription tests need an org that pays through Stripe."""
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))
    return org_id


def _webhook_payload(event_id: str, event_type: str, obj: dict) -> bytes:
    return json.dumps({"id": event_id, "type": event_type, "data": {"object": obj}}).encode()


def test_there_is_no_self_service_signup(anon_client, pg_conn):
    """Ondatrace is invite-only: an anonymous visitor can neither load a signup page nor create an org or
    an account by posting to where one used to be."""
    assert anon_client.get("/signup").status_code == 404

    resp = anon_client.post(
        "/signup",
        data={"org_name": "Outsider Inc", "email": "outsider@example.com", "password": "hunter2222"},
    )

    assert resp.status_code in (404, 405)
    assert "session_token" not in resp.cookies
    assert pg_conn.execute("SELECT count(*) AS n FROM orgs WHERE name = 'Outsider Inc'").fetchone()["n"] == 0
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM users WHERE lower(email) = 'outsider@example.com'"
    ).fetchone()["n"] == 0


def test_choose_agents_page_renders_plan_descriptions(client, pg_conn, org_id, paying_org):
    seed_agent_billing_plan(pg_conn, "status", "price_status", description="Tells you if a project is really on track.")

    resp = client.get(f"/orgs/{org_id}/billing/choose-agents")
    assert resp.status_code == 200
    assert "Tells you if a project is really on track." in resp.text


def _is_checked(html: str, agent_name: str) -> bool:
    return re.search(rf'value="{agent_name}"[^>]*checked', html) is not None


def test_choose_agents_bundle_query_param_prechecks_the_right_agents(client, pg_conn, org_id, paying_org):
    seed_agent_billing_plan(pg_conn, "intake", "price_intake")
    seed_agent_billing_plan(pg_conn, "status", "price_status")
    seed_agent_billing_plan(pg_conn, "risk", "price_risk")
    seed_agent_billing_plan(pg_conn, "portfolio", "price_portfolio")

    resp = client.get(f"/orgs/{org_id}/billing/choose-agents?bundle=solo_pm")
    assert resp.status_code == 200
    # Solo PM = intake, status, risk -- checked; portfolio is not in that bundle -- unchecked.
    assert _is_checked(resp.text, "intake")
    assert _is_checked(resp.text, "status")
    assert _is_checked(resp.text, "risk")
    assert not _is_checked(resp.text, "portfolio")


def test_choose_agents_unrecognized_bundle_falls_back_to_no_precheck(client, pg_conn, org_id, paying_org):
    seed_agent_billing_plan(pg_conn, "status", "price_status")

    resp = client.get(f"/orgs/{org_id}/billing/choose-agents?bundle=not_a_real_bundle")
    assert resp.status_code == 200
    assert not _is_checked(resp.text, "status")


def test_choose_agents_rejects_zero_selected(client, pg_conn, org_id, fake_stripe_client, paying_org):
    seed_agent_billing_plan(pg_conn, "status", "price_status")

    resp = client.post(f"/orgs/{org_id}/billing/choose-agents", data={})
    assert resp.status_code == 200  # follows the redirect back to choose-agents
    assert "Select at least one agent" in resp.text
    assert fake_stripe_client.customers == {}


def test_choose_agents_creates_customer_once_and_reuses_it(client, pg_conn, org_id, fake_stripe_client, paying_org):
    seed_agent_billing_plan(pg_conn, "status", "price_status")

    client.post(f"/orgs/{org_id}/billing/choose-agents", data={"agent_name": ["status"]})
    client.post(f"/orgs/{org_id}/billing/choose-agents", data={"agent_name": ["status"]})

    assert len(fake_stripe_client.customers) == 1
    org_row = pg_conn.execute("SELECT stripe_customer_id FROM orgs WHERE id = %s", (org_id,)).fetchone()
    assert org_row["stripe_customer_id"] in fake_stripe_client.customers


def test_choose_agents_redirects_to_stripe_checkout_url(client, pg_conn, org_id, fake_stripe_client, paying_org):
    seed_agent_billing_plan(pg_conn, "status", "price_status")

    resp = client.post(
        f"/orgs/{org_id}/billing/choose-agents", data={"agent_name": ["status"]}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith("https://checkout.stripe.example/")
    assert len(fake_stripe_client.checkout_sessions) == 1


def test_webhook_checkout_completed_grants_only_purchased_agents(
    client, pg_conn, org_id, fake_stripe_client, paying_org):
    seed_agent_billing_plan(pg_conn, "status", "price_status")
    seed_agent_billing_plan(pg_conn, "risk", "price_risk")
    seed_agent_billing_plan(pg_conn, "comms", "price_comms")  # not purchased

    client.post(f"/orgs/{org_id}/billing/choose-agents", data={"agent_name": ["status", "risk"]})
    subscription_id = fake_stripe_client.checkout_sessions[-1]["subscription_id"]

    payload = _webhook_payload(
        "evt_checkout_1", "checkout.session.completed",
        {"client_reference_id": org_id, "subscription": subscription_id},
    )
    resp = client.post("/webhooks/stripe", content=payload, headers={"stripe-signature": "t=1,v1=fake"})
    assert resp.status_code == 200

    enabled = {
        r["agent_name"] for r in pg_conn.execute(
            "SELECT agent_name FROM org_entitlements WHERE org_id = %s AND enabled = true", (org_id,)
        ).fetchall()
    }
    assert enabled == {"status", "risk"}

    org_row = pg_conn.execute("SELECT stripe_subscription_id FROM orgs WHERE id = %s", (org_id,)).fetchone()
    assert org_row["stripe_subscription_id"] == subscription_id


def test_webhook_idempotency_skips_a_replayed_event(client, pg_conn, org_id, fake_stripe_client, paying_org):
    seed_agent_billing_plan(pg_conn, "status", "price_status")
    client.post(f"/orgs/{org_id}/billing/choose-agents", data={"agent_name": ["status"]})
    subscription_id = fake_stripe_client.checkout_sessions[-1]["subscription_id"]

    payload = _webhook_payload(
        "evt_replay_1", "checkout.session.completed",
        {"client_reference_id": org_id, "subscription": subscription_id},
    )
    client.post("/webhooks/stripe", content=payload, headers={"stripe-signature": "t=1,v1=fake"})

    from pmo_agents.entitlements import revoke_entitlement
    revoke_entitlement(pg_conn, org_id, "status")  # simulate a manual change after first processing

    resp = client.post("/webhooks/stripe", content=payload, headers={"stripe-signature": "t=1,v1=fake"})
    assert resp.status_code == 200
    assert resp.json()["status"] == "already processed"

    row = pg_conn.execute(
        "SELECT enabled FROM org_entitlements WHERE org_id = %s AND agent_name = 'status'", (org_id,)
    ).fetchone()
    assert row["enabled"] is False  # the replay was skipped, not reprocessed


def test_webhook_subscription_deleted_revokes_all_entitlements(
    client, pg_conn, org_id, fake_stripe_client, paying_org):
    seed_agent_billing_plan(pg_conn, "status", "price_status")
    seed_agent_billing_plan(pg_conn, "risk", "price_risk")
    client.post(f"/orgs/{org_id}/billing/choose-agents", data={"agent_name": ["status", "risk"]})
    subscription_id = fake_stripe_client.checkout_sessions[-1]["subscription_id"]

    client.post(
        "/webhooks/stripe",
        content=_webhook_payload(
            "evt_checkout_2", "checkout.session.completed",
            {"client_reference_id": org_id, "subscription": subscription_id},
        ),
        headers={"stripe-signature": "t=1,v1=fake"},
    )

    resp = client.post(
        "/webhooks/stripe",
        content=_webhook_payload(
            "evt_deleted_1", "customer.subscription.deleted",
            {"id": subscription_id, "status": "canceled", "items": {"data": []}},
        ),
        headers={"stripe-signature": "t=1,v1=fake"},
    )
    assert resp.status_code == 200

    enabled_count = pg_conn.execute(
        "SELECT count(*) AS n FROM org_entitlements WHERE org_id = %s AND enabled = true", (org_id,)
    ).fetchone()["n"]
    assert enabled_count == 0


def test_manage_agents_add_and_remove_updates_the_real_subscription_items(
    client, pg_conn, org_id, fake_stripe_client, paying_org):
    seed_agent_billing_plan(pg_conn, "status", "price_status")
    seed_agent_billing_plan(pg_conn, "risk", "price_risk")
    seed_agent_billing_plan(pg_conn, "comms", "price_comms")

    client.post(f"/orgs/{org_id}/billing/choose-agents", data={"agent_name": ["status", "risk"]})
    subscription_id = fake_stripe_client.checkout_sessions[-1]["subscription_id"]
    client.post(
        "/webhooks/stripe",
        content=_webhook_payload(
            "evt_checkout_3", "checkout.session.completed",
            {"client_reference_id": org_id, "subscription": subscription_id},
        ),
        headers={"stripe-signature": "t=1,v1=fake"},
    )

    # Remove "risk", add "comms" -- keep "status".
    resp = client.post(
        f"/orgs/{org_id}/billing/manage-agents", data={"agent_name": ["status", "comms"]},
    )
    assert resp.status_code == 200

    active_price_ids = {
        item["price"]["id"] for item in fake_stripe_client.subscriptions[subscription_id]["items"]["data"]
    }
    assert active_price_ids == {"price_status", "price_comms"}


def test_manage_agents_no_op_when_nothing_changes(client, pg_conn, org_id, fake_stripe_client, paying_org):
    seed_agent_billing_plan(pg_conn, "status", "price_status")
    client.post(f"/orgs/{org_id}/billing/choose-agents", data={"agent_name": ["status"]})
    subscription_id = fake_stripe_client.checkout_sessions[-1]["subscription_id"]
    client.post(
        "/webhooks/stripe",
        content=_webhook_payload(
            "evt_checkout_4", "checkout.session.completed",
            {"client_reference_id": org_id, "subscription": subscription_id},
        ),
        headers={"stripe-signature": "t=1,v1=fake"},
    )

    resp = client.post(f"/orgs/{org_id}/billing/manage-agents", data={"agent_name": ["status"]})
    assert resp.status_code == 200
    active_price_ids = {
        item["price"]["id"] for item in fake_stripe_client.subscriptions[subscription_id]["items"]["data"]
    }
    assert active_price_ids == {"price_status"}


def test_billing_routes_403_for_org_the_user_has_no_access_to(client, pg_conn):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    other_org_id = str(other_org_row["id"])

    resp = client.get(f"/orgs/{other_org_id}/billing/choose-agents")
    assert resp.status_code == 403

    resp = client.get(f"/orgs/{other_org_id}/billing/manage-agents")
    assert resp.status_code == 403


def test_legacy_billing_setup_page_seeds_currently_enabled_agents(client, pg_conn, org_id, paying_org):
    from pmo_agents.entitlements import grant_entitlement

    seed_agent_billing_plan(pg_conn, "status", "price_status")
    seed_agent_billing_plan(pg_conn, "risk", "price_risk")
    grant_entitlement(pg_conn, org_id, "status")

    resp = client.get(f"/orgs/{org_id}/billing/setup")
    assert resp.status_code == 200

    def _is_checked(agent_name: str) -> bool:
        match = re.search(rf'value="{agent_name}"[^>]*>', resp.text)
        assert match is not None, f"no checkbox found for {agent_name}"
        return "checked" in match.group(0)

    assert _is_checked("status") is True
    assert _is_checked("risk") is False


def test_merch_checkout_route_is_not_part_of_the_active_site(client, org_id):
    resp = client.post(f"/orgs/{org_id}/merch/checkout/mug_logo", follow_redirects=False)
    assert resp.status_code == 404

def test_webhook_merch_purchase_with_missing_address_is_a_silent_no_op(
    client, pg_conn, org_id, test_user,
):
    """A malformed/stale merch webhook (e.g. the user's address vanished between checkout and
    payment confirmation) must never turn a real Stripe payment into a 5xx -- create_purchase_order
    raising ValueError is swallowed, not propagated."""
    payload = _webhook_payload(
        "evt_merch_2", "checkout.session.completed",
        {
            "id": "cs_orphan", "metadata": {
                "kind": "merch_purchase", "user_id": test_user["id"], "product_key": "mug_logo",
            },
        },
    )
    resp = client.post("/webhooks/stripe", content=payload, headers={"stripe-signature": "t=1,v1=fake"})
    assert resp.status_code == 200

    count = pg_conn.execute(
        "SELECT count(*) AS n FROM merch_orders WHERE user_id = %s", (test_user["id"],)
    ).fetchone()["n"]
    assert count == 0


def test_blocked_org_redirects_any_org_scoped_page_to_billing_setup(client, pg_conn, org_id):
    """org_id defaults billing_exempt=true (see tests/conftest.py) precisely so most tests never trip
    this -- flip it off here to prove the real block itself fires for an org with no Stripe
    customer, not exempt, and with no legacy grace period at all."""
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))

    resp = client.get(f"/orgs/{org_id}/projects", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/billing/setup?blocked=1"


def test_billing_exempt_bypasses_the_billing_block(client, pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET billing_exempt = true WHERE id = %s", (org_id,))
    resp = client.get(f"/orgs/{org_id}/projects", follow_redirects=False)
    assert resp.status_code == 200


def test_active_legacy_grace_period_is_not_blocked(client, pg_conn, org_id):
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt = false, legacy_grace_period_ends_at = now() + interval '1 day' "
        "WHERE id = %s",
        (org_id,),
    )
    resp = client.get(f"/orgs/{org_id}/projects", follow_redirects=False)
    assert resp.status_code == 200


def test_expired_legacy_grace_period_is_blocked(client, pg_conn, org_id):
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt = false, legacy_grace_period_ends_at = now() - interval '1 day' "
        "WHERE id = %s",
        (org_id,),
    )
    resp = client.get(f"/orgs/{org_id}/projects", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/billing/setup?blocked=1"


def test_billing_setup_route_itself_is_exempt_from_the_block(client, pg_conn, org_id):
    """Without this exemption, a blocked org's own fix page would redirect to itself forever."""
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))
    resp = client.get(f"/orgs/{org_id}/billing/setup?blocked=1")
    assert resp.status_code == 200
    assert "hasn&#39;t set up billing" in resp.text or "hasn't set up billing" in resp.text


def test_billing_setup_blocked_banner_visible_to_a_non_owner_member(member_client, pg_conn, org_id):
    """billing_setup_form deliberately depends on require_org_access, not require_org_owner, so
    ANY member of a blocked org can see why -- only the actual submit action stays Owner-gated."""
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))
    resp = member_client.get(f"/orgs/{org_id}/billing/setup?blocked=1")
    assert resp.status_code == 200
    assert "An Owner of this org needs to complete this step." in resp.text


def test_billing_setup_blocked_banner_absent_when_not_blocked(client, org_id, paying_org):
    resp = client.get(f"/orgs/{org_id}/billing/setup")
    assert resp.status_code == 200
    assert "hasn&#39;t set up billing" not in resp.text
    assert "hasn't set up billing" not in resp.text


def test_a_plain_member_gets_403_on_billing_routes(member_client, org_id):
    """Billing is Owner-only (Phase 56) -- a plain Member (member_client's own injected identity)
    is real org membership, just not the Owner role."""
    assert member_client.get(f"/orgs/{org_id}/billing/manage-agents").status_code == 403
    assert member_client.get(f"/orgs/{org_id}/billing/choose-agents").status_code == 403
    assert member_client.post(f"/orgs/{org_id}/billing/manage-agents").status_code == 403


def test_a_billing_exempt_org_never_sees_checkout(client, pg_conn, org_id, fake_stripe_client):
    """An exempt org's billing is arranged by the operator: its billing pages say so, and never show
    per-agent pricing or start a Stripe checkout, customer or portal session."""
    seed_agent_billing_plan(pg_conn, "status", "price_status")
    for path in ("manage-agents", "choose-agents", "setup", "setup?blocked=1"):
        resp = client.get(f"/orgs/{org_id}/billing/{path}")
        assert resp.status_code == 200
        assert "arranged separately" in resp.text
        assert 'name="agent_name"' not in resp.text

    for path in ("choose-agents", "manage-agents", "portal"):
        resp = client.post(f"/orgs/{org_id}/billing/{path}", data={"agent_name": "status"}, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == f"/orgs/{org_id}/billing/manage-agents"
    assert not fake_stripe_client.customers
    assert not fake_stripe_client.checkout_sessions and not fake_stripe_client.portal_sessions


# --- Payment failures, renewals and money-at-risk events -------------------------------------

def _post_event(client, event_id: str, event_type: str, obj: dict):
    return client.post(
        "/webhooks/stripe", content=_webhook_payload(event_id, event_type, obj),
        headers={"stripe-signature": "t=1,v1=fake"},
    )


def _subscribed_org(client, pg_conn, org_id, fake_stripe_client) -> str:
    seed_agent_billing_plan(pg_conn, "status", "price_status")
    client.post(f"/orgs/{org_id}/billing/choose-agents", data={"agent_name": ["status"]})
    subscription_id = fake_stripe_client.checkout_sessions[-1]["subscription_id"]
    _post_event(client, "evt_sub_checkout", "checkout.session.completed",
                {"client_reference_id": org_id, "subscription": subscription_id})
    return subscription_id


def _enabled(pg_conn, org_id) -> set[str]:
    rows = pg_conn.execute(
        "SELECT agent_name FROM org_entitlements WHERE org_id = %s AND enabled = true", (org_id,)
    ).fetchall()
    return {r["agent_name"] for r in rows}


def test_past_due_keeps_access_while_stripe_retries(client, pg_conn, org_id, fake_stripe_client, paying_org):
    subscription_id = _subscribed_org(client, pg_conn, org_id, fake_stripe_client)
    items = fake_stripe_client.subscriptions[subscription_id]["items"]

    _post_event(client, "evt_past_due", "customer.subscription.updated",
                {"id": subscription_id, "status": "past_due", "items": items})
    assert _enabled(pg_conn, org_id) == {"status"}

    _post_event(client, "evt_unpaid", "customer.subscription.updated",
                {"id": subscription_id, "status": "unpaid", "items": items})
    assert _enabled(pg_conn, org_id) == set()


def test_failed_invoice_emails_the_org_owners(
    client, pg_conn, org_id, fake_stripe_client, fake_email_sender, test_user, paying_org,
):
    subscription_id = _subscribed_org(client, pg_conn, org_id, fake_stripe_client)

    resp = _post_event(client, "evt_inv_failed", "invoice.payment_failed", {
        "id": "in_1", "customer": "cus_x",
        "parent": {"subscription_details": {"subscription": subscription_id}},
    })
    assert resp.status_code == 200
    to, subject, body = fake_email_sender.sent[-1]
    assert to == [test_user["email"]]
    assert "didn't go through" in subject
    assert f"/orgs/{org_id}/billing/manage-agents" in body
    assert _enabled(pg_conn, org_id) == {"status"}  # nothing taken away yet


def test_paid_invoice_restores_access(client, pg_conn, org_id, fake_stripe_client, paying_org):
    subscription_id = _subscribed_org(client, pg_conn, org_id, fake_stripe_client)
    from pmo_agents.entitlements import revoke_entitlement
    revoke_entitlement(pg_conn, org_id, "status")

    _post_event(client, "evt_inv_paid", "invoice.paid",
                {"id": "in_2", "subscription": subscription_id})  # pre-2025 invoice shape
    assert _enabled(pg_conn, org_id) == {"status"}


def test_dispute_is_sent_to_the_ondatrace_inbox(
    client, pg_conn, org_id, fake_email_sender, monkeypatch,
):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "notification_from_email", "ops@example.test")

    resp = _post_event(client, "evt_dispute", "charge.dispute.created", {
        "id": "dp_1", "charge": "ch_1", "amount": 4900, "currency": "usd", "reason": "fraudulent",
    })
    assert resp.status_code == 200
    to, subject, body = fake_email_sender.sent[-1]
    assert to == ["ops@example.test"]
    assert subject == "Stripe dispute opened"
    assert "49.00 USD" in body and "ch_1" in body and "fraudulent" in body


def test_unpaid_merch_session_creates_no_order_until_payment_succeeds(client, test_user, monkeypatch):
    from webapp.routes import billing as billing_routes
    created = []
    monkeypatch.setattr(billing_routes, "create_purchase_order",
                        lambda conn, user_id, product_key, session_id: created.append(session_id))
    session = {
        "id": "cs_ach", "payment_status": "unpaid", "metadata": {
            "kind": "merch_purchase", "user_id": test_user["id"], "product_key": "mug_logo",
        },
    }

    _post_event(client, "evt_merch_unpaid", "checkout.session.completed", session)
    assert created == []

    _post_event(client, "evt_merch_paid", "checkout.session.async_payment_succeeded",
                {**session, "payment_status": "paid"})
    assert created == ["cs_ach"]


# --- Paid pilots billed by invoice ----------------------------------------------------------

def _pilot_invoice(org_customer: str, **overrides) -> dict:
    invoice = {
        "id": "in_pilot_1", "customer": org_customer, "collection_method": "send_invoice",
        "number": "ONDA-0001", "status": "open", "amount_due": 250000, "amount_paid": 0,
        "amount_remaining": 250000, "currency": "usd", "due_date": 1767225600,
        "hosted_invoice_url": "https://invoice.stripe.example/i/1",
        "parent": {"subscription_details": {"subscription": "sub_pilot"}},
    }
    invoice.update(overrides)
    return invoice


@pytest.fixture
def invoiced_pilot(pg_conn, org_id) -> str:
    """The shared test org is already a pilot; give it a Stripe customer and invoice subscription."""
    pg_conn.execute(
        "UPDATE orgs SET stripe_customer_id = 'cus_pilot', invoice_subscription_id = 'sub_pilot' "
        "WHERE id = %s", (org_id,),
    )
    return "cus_pilot"


def test_pilot_billing_page_lists_invoices_with_a_pay_link(client, org_id, invoiced_pilot):
    _post_event(client, "evt_inv_final", "invoice.finalized", _pilot_invoice(invoiced_pilot))

    page = client.get(f"/orgs/{org_id}/billing/invoices").text
    assert "ONDA-0001" in page and "2500.00 USD" in page
    assert "https://invoice.stripe.example/i/1" in page and "View and pay" in page


def test_overdue_invoice_alerts_the_inbox_and_keeps_access(
    client, pg_conn, org_id, invoiced_pilot, fake_email_sender, monkeypatch,
):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "notification_from_email", "ops@example.test")
    before = _enabled(pg_conn, org_id)

    _post_event(client, "evt_inv_overdue", "invoice.overdue", _pilot_invoice(invoiced_pilot))

    to, subject, body = fake_email_sender.sent[-1]
    assert to == ["ops@example.test"] and subject.startswith("Invoice overdue")
    assert "2500.00 USD" in body and "ONDA-0001" in body
    assert _enabled(pg_conn, org_id) == before
    row = pg_conn.execute("SELECT overdue, status FROM org_invoices WHERE stripe_invoice_id = 'in_pilot_1'").fetchone()
    assert row["overdue"] is True and row["status"] == "open"
    assert "Overdue" in client.get(f"/orgs/{org_id}/billing/invoices").text


def test_paid_pilot_invoice_is_recorded_and_never_touches_entitlements(
    client, pg_conn, org_id, invoiced_pilot, fake_stripe_client,
):
    # Even a subscription with no agent prices on it must not switch a pilot's agents off.
    fake_stripe_client.subscriptions["sub_pilot"] = {"id": "sub_pilot", "status": "active", "items": {"data": []}}
    seed_agent_billing_plan(pg_conn, "status", "price_status")
    from pmo_agents.entitlements import grant_entitlement
    grant_entitlement(pg_conn, org_id, "status")
    before = _enabled(pg_conn, org_id)
    assert before == {"status"}

    _post_event(client, "evt_inv_paid_pilot", "invoice.paid",
                _pilot_invoice(invoiced_pilot, status="paid", amount_paid=250000))

    assert _enabled(pg_conn, org_id) == before
    row = pg_conn.execute("SELECT status FROM org_invoices WHERE stripe_invoice_id = 'in_pilot_1'").fetchone()
    assert row["status"] == "paid"


def test_failed_attempt_on_an_emailed_invoice_sends_no_card_email(
    client, org_id, invoiced_pilot, fake_email_sender,
):
    _post_event(client, "evt_inv_fail_pilot", "invoice.payment_failed", _pilot_invoice(invoiced_pilot))
    assert fake_email_sender.sent == []


def test_invoices_page_stays_open_while_purchasing_is_paused(client, org_id, invoiced_pilot, monkeypatch):
    from pmo_agents.config import settings
    monkeypatch.setattr(settings, "pilot_paused_features", ["purchasing"])
    assert client.get(f"/orgs/{org_id}/billing/manage-agents").status_code == 404
    assert client.get(f"/orgs/{org_id}/billing/invoices").status_code == 200


def test_invoices_page_is_owner_only(member_client, org_id):
    assert member_client.get(f"/orgs/{org_id}/billing/invoices").status_code == 403


# --- Pilots check out with a pilot code -----------------------------------------------------

def test_a_pilot_that_is_not_exempt_goes_through_checkout(client, pg_conn, org_id, fake_stripe_client):
    """New pilots aren't billing-exempt: they pick agents and enter the pilot code at checkout."""
    pg_conn.execute("UPDATE orgs SET is_pilot = true, billing_exempt = false WHERE id = %s", (org_id,))
    seed_agent_billing_plan(pg_conn, "status", "price_status")

    assert client.get(f"/orgs/{org_id}/today", follow_redirects=False).status_code in (302, 303)
    page = client.get(f"/orgs/{org_id}/billing/choose-agents").text
    assert 'name="agent_name"' in page and "pilot code" in page

    resp = client.post(f"/orgs/{org_id}/billing/choose-agents", data={"agent_name": ["status"]},
                       follow_redirects=False)
    assert resp.headers["location"].startswith("https://checkout.stripe.example/")
    subscription_id = fake_stripe_client.checkout_sessions[-1]["subscription_id"]
    _post_event(client, "evt_pilot_checkout", "checkout.session.completed",
                {"client_reference_id": org_id, "subscription": subscription_id})
    assert _enabled(pg_conn, org_id) == {"status"}


def test_purchasing_is_open_by_default():
    from pmo_agents.config import Settings
    assert "purchasing" not in Settings.model_fields["pilot_paused_features"].default
