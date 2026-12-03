"""Billing an org by Stripe invoice instead of checkout, run by an operator
(`python -m webapp.cli invoice-org`), for a customer whose finance team needs invoices.

Stripe emails the invoice; the customer pays by card or bank transfer on Stripe's hosted invoice
page. A recurring Price starts a subscription that invoices every period; a one-time Price sends a
single invoice. The org must be billing_exempt: its agents are granted by the operator and never
depend on payment, and an overdue invoice only alerts the Ondatrace inbox (webapp/routes/billing.py).
"""

from __future__ import annotations

from pmo_agents.billing.stripe_client import StripeClient

DEFAULT_DAYS_UNTIL_DUE = 30


def start_invoice_billing(
    conn, stripe_client: StripeClient, org_id: str, price_id: str, billing_email: str | None = None,
    days_until_due: int = DEFAULT_DAYS_UNTIL_DUE,
) -> dict:
    org = conn.execute(
        "SELECT id, name, billing_exempt, stripe_customer_id, invoice_subscription_id FROM orgs WHERE id = %s",
        (org_id,),
    ).fetchone()
    if org is None:
        raise ValueError("no organization with that id")
    if not org["billing_exempt"]:
        raise ValueError(
            "this organization pays through checkout; run set-billing-exempt --on first if it should "
            "pay by invoice instead (and grant its agents with grant-entitlements)"
        )
    if days_until_due < 1:
        raise ValueError("days until due must be at least 1")

    price = stripe_client.get_price(price_id)
    if not price.get("active", True):
        raise ValueError("that Stripe price is archived")
    recurring = price.get("type") == "recurring"
    if recurring and org["invoice_subscription_id"]:
        raise ValueError(
            "this organization already has an invoice subscription "
            f"({org['invoice_subscription_id']}); change or cancel it in the Stripe Dashboard"
        )

    customer_id = org["stripe_customer_id"]
    if customer_id is None:
        email = billing_email or _first_owner_email(conn, org_id)
        if email is None:
            raise ValueError("no billing email given and the organization has no owner")
        customer_id = stripe_client.create_customer(email, org_id, name=org["name"])
        conn.execute("UPDATE orgs SET stripe_customer_id = %s WHERE id = %s", (customer_id, org_id))

    result = {
        "org_id": org_id, "customer_id": customer_id, "price_id": price_id,
        "amount": f"{price.get('unit_amount', 0) / 100:.2f} {str(price.get('currency', '')).upper()}",
        "days_until_due": days_until_due,
    }
    if recurring:
        subscription_id = stripe_client.create_invoice_subscription(
            customer_id, org_id, price_id, days_until_due,
        )
        conn.execute(
            "UPDATE orgs SET invoice_subscription_id = %s WHERE id = %s", (subscription_id, org_id),
        )
        interval = (price.get("recurring") or {}).get("interval", "period")
        result.update(kind="recurring", subscription_id=subscription_id, billed_every=interval)
    else:
        invoice_id = stripe_client.send_one_off_invoice(customer_id, org_id, price_id, days_until_due)
        result.update(kind="one_off", invoice_id=invoice_id)
    return result


def _first_owner_email(conn, org_id: str) -> str | None:
    row = conn.execute(
        "SELECT u.email FROM user_orgs uo JOIN users u ON u.id = uo.user_id "
        "WHERE uo.org_id = %s AND uo.is_owner = true ORDER BY uo.created_at NULLS LAST, u.email LIMIT 1",
        (org_id,),
    ).fetchone()
    return row["email"] if row else None
