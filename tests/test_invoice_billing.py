"""Billing an org by Stripe invoice (pmo_agents/billing/invoice_billing.py), against the
fake Stripe client: no real Stripe calls."""

from __future__ import annotations

import pytest

from pmo_agents.billing.invoice_billing import start_invoice_billing
from tests.fixtures.stripe_fixtures import FakeStripeClient


@pytest.fixture
def stripe_client() -> FakeStripeClient:
    client = FakeStripeClient()
    client.add_price("price_monthly", 250000, interval="month")
    client.add_price("price_once", 900000, interval=None)
    return client


@pytest.fixture
def owner_email(pg_conn, org_id) -> str:
    user = pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES ('owner@acme.test', 'x') RETURNING id"
    ).fetchone()
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, true)", (user["id"], org_id)
    )
    return "owner@acme.test"


def test_recurring_price_starts_an_invoice_subscription(pg_conn, org_id, stripe_client, owner_email):
    result = start_invoice_billing(pg_conn, stripe_client, org_id, "price_monthly")

    assert result["kind"] == "recurring" and result["billed_every"] == "month"
    assert result["amount"] == "2500.00 USD"
    sub = stripe_client.subscriptions[result["subscription_id"]]
    assert sub["collection_method"] == "send_invoice" and sub["days_until_due"] == 30
    assert stripe_client.customers[result["customer_id"]]["email"] == owner_email

    org = pg_conn.execute(
        "SELECT stripe_customer_id, stripe_subscription_id, invoice_subscription_id FROM orgs WHERE id = %s",
        (org_id,),
    ).fetchone()
    assert org["stripe_customer_id"] == result["customer_id"]
    assert org["invoice_subscription_id"] == result["subscription_id"]
    assert org["stripe_subscription_id"] is None  # that column drives entitlements; exempt orgs stay out


def test_one_time_price_sends_a_single_invoice_to_the_given_email(pg_conn, org_id, stripe_client):
    result = start_invoice_billing(
        pg_conn, stripe_client, org_id, "price_once", billing_email="ap@acme.test", days_until_due=45,
    )

    assert result["kind"] == "one_off"
    assert stripe_client.invoices == [{
        "id": result["invoice_id"], "customer": result["customer_id"], "price_id": "price_once",
        "days_until_due": 45, "sent": True,
    }]
    assert stripe_client.customers[result["customer_id"]]["email"] == "ap@acme.test"


def test_existing_customer_is_reused(pg_conn, org_id, stripe_client, owner_email):
    first = start_invoice_billing(pg_conn, stripe_client, org_id, "price_once")
    second = start_invoice_billing(pg_conn, stripe_client, org_id, "price_once")
    assert first["customer_id"] == second["customer_id"]
    assert len(stripe_client.customers) == 1


def test_a_second_recurring_subscription_is_refused(pg_conn, org_id, stripe_client, owner_email):
    start_invoice_billing(pg_conn, stripe_client, org_id, "price_monthly")
    with pytest.raises(ValueError, match="already has an invoice subscription"):
        start_invoice_billing(pg_conn, stripe_client, org_id, "price_monthly")


def test_only_billing_exempt_orgs(pg_conn, org_id, stripe_client, owner_email):
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))
    with pytest.raises(ValueError, match="pays through checkout"):
        start_invoice_billing(pg_conn, stripe_client, org_id, "price_monthly")
    assert stripe_client.customers == {}


def test_no_email_and_no_owner_is_refused(pg_conn, org_id, stripe_client):
    with pytest.raises(ValueError, match="no billing email"):
        start_invoice_billing(pg_conn, stripe_client, org_id, "price_monthly")
