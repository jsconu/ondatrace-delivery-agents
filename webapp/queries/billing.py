"""Stripe linkage on an org, the billable-agent-plan catalog, webhook idempotency, and which
agents an org actually has entitled."""

from __future__ import annotations


def get_org_by_stripe_subscription_id(conn, subscription_id: str) -> dict | None:
    """The webhook's own reverse-lookup -- customer.subscription.updated/.deleted events carry
    only the subscription id, never org_id or client_reference_id directly."""
    row = conn.execute(
        "SELECT * FROM orgs WHERE stripe_subscription_id = %s", (subscription_id,)
    ).fetchone()
    return dict(row) if row else None


def get_org_by_stripe_customer_id(conn, customer_id: str) -> dict | None:
    """For events whose object names the Stripe customer but no subscription (refunds, and
    invoices whose subscription this app hasn't recorded)."""
    row = conn.execute("SELECT * FROM orgs WHERE stripe_customer_id = %s", (customer_id,)).fetchone()
    return dict(row) if row else None


def list_org_owner_emails(conn, org_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT u.email FROM user_orgs uo JOIN users u ON u.id = uo.user_id "
        "WHERE uo.org_id = %s AND uo.is_owner = true ORDER BY u.email",
        (org_id,),
    ).fetchall()
    return [r["email"] for r in rows]


def upsert_org_invoice(conn, org_id: str, invoice: dict, overdue: bool = False) -> None:
    """The invoice as Stripe last reported it. overdue only ever turns on: a later event about
    the same invoice (paid, voided) settles it through status instead."""
    due = invoice.get("due_date")
    conn.execute(
        "INSERT INTO org_invoices (stripe_invoice_id, org_id, number, status, amount_due, amount_paid, "
        "currency, due_at, hosted_invoice_url, overdue) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, to_timestamp(%s), %s, %s) "
        "ON CONFLICT (stripe_invoice_id) DO UPDATE SET number = EXCLUDED.number, "
        "status = EXCLUDED.status, amount_due = EXCLUDED.amount_due, amount_paid = EXCLUDED.amount_paid, "
        "currency = EXCLUDED.currency, due_at = EXCLUDED.due_at, "
        "hosted_invoice_url = COALESCE(EXCLUDED.hosted_invoice_url, org_invoices.hosted_invoice_url), "
        "overdue = org_invoices.overdue OR EXCLUDED.overdue, updated_at = now()",
        (
            invoice["id"], org_id, invoice.get("number"), invoice.get("status") or "open",
            invoice.get("amount_due") or 0, invoice.get("amount_paid") or 0,
            invoice.get("currency") or "usd", due, invoice.get("hosted_invoice_url"), overdue,
        ),
    )


def list_org_invoices(conn, org_id: str, limit: int = 24) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM org_invoices WHERE org_id = %s AND status <> 'draft' "
        "ORDER BY created_at DESC LIMIT %s",
        (org_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def set_org_stripe_customer(conn, org_id: str, stripe_customer_id: str) -> None:
    conn.execute("UPDATE orgs SET stripe_customer_id = %s WHERE id = %s", (stripe_customer_id, org_id))


def set_org_stripe_subscription(conn, org_id: str, stripe_subscription_id: str) -> None:
    conn.execute(
        "UPDATE orgs SET stripe_subscription_id = %s WHERE id = %s", (stripe_subscription_id, org_id)
    )


def list_agent_billing_plans(conn) -> list[dict]:
    rows = conn.execute("SELECT * FROM agent_billing_plans ORDER BY display_name").fetchall()
    return [dict(r) for r in rows]


def get_agent_billing_plans_by_name(conn) -> dict[str, dict]:
    """Same rows as list_agent_billing_plans, keyed by agent_name -- shared by every billing route
    that needs to look a plan up by the agent names a form posted, so the lookup dict is built in
    exactly one place."""
    return {p["agent_name"]: p for p in list_agent_billing_plans(conn)}


def has_webhook_event_been_processed(conn, event_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM stripe_webhook_events WHERE event_id = %s", (event_id,)
    ).fetchone()
    return row is not None


def fetch_enabled_agent_names(conn, org_id: str) -> set[str]:
    rows = conn.execute(
        "SELECT agent_name FROM org_entitlements WHERE org_id = %s AND enabled = true", (org_id,)
    ).fetchall()
    return {r["agent_name"] for r in rows}


def record_webhook_event(conn, event_id: str, event_type: str) -> None:
    conn.execute(
        "INSERT INTO stripe_webhook_events (event_id, event_type) VALUES (%s, %s) "
        "ON CONFLICT (event_id) DO NOTHING",
        (event_id, event_type),
    )
