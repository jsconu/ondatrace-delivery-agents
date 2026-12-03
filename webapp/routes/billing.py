"""Stripe subscription billing (Phase 40). Self-service signup was removed for the invite-only
design-partner pilot (see the Signup section below). Checkout is Stripe's own hosted
page -- the server only ever creates a Checkout Session and 303-redirects to its URL, so this
whole flow needs zero client-side JS, consistent with the rest of this app. Entitlements are
granted/revoked ONLY from the webhook handler below -- the success_url page a browser lands on
after Checkout is UX-only and authoritative for nothing, so a user who navigates there without
paying gains no access. Stripe's own hosted Billing Portal owns payment-method updates, invoices,
and full cancellation; this app's own code only owns the one genuinely custom piece -- WHICH
specific agents are active -- since the Portal isn't well-suited to arbitrary multi-item
a-la-carte selection.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.billing import plans as billing_plans
from pmo_agents.billing.stripe_client import StripeClient
from pmo_agents.config import settings
from pmo_agents.entitlements import grant_entitlement, revoke_entitlement
from pmo_agents.merch.tools import create_purchase_order
from pmo_agents.notifications.email import EmailSender
from webapp import queries
from webapp.auth import require_org_access, require_org_owner
from webapp.billing_bundles import STARTER_BUNDLES
from webapp.deps import get_db, get_email_sender, get_stripe_client, public_base_url
from webapp.templating import templates
from webapp.org_access import lite_setup_destination

router = APIRouter()
logger = logging.getLogger(__name__)


def _base_url(request: Request) -> str:
    return public_base_url(request)


def _exempt_org(conn, org_id: str) -> dict | None:
    """The org when it's billing_exempt, else None. Its billing is arranged by the operator (free,
    or by Stripe invoice), so its billing pages show its invoices instead of offering checkout,
    and Stripe never changes its agents. Pilots are not exempt by default: they check out with a
    pilot promotion code."""
    row = conn.execute("SELECT id, name, billing_exempt FROM orgs WHERE id = %s", (org_id,)).fetchone()
    return row if row is not None and row["billing_exempt"] else None


def _exempt_billing_page(request: Request, org: dict, conn):
    invoices = queries.list_org_invoices(conn, str(org["id"]))
    return templates.TemplateResponse(
        request, "pilot_billing.html",
        {"org_id": str(org["id"]), "org_name": org["name"], "invoices": invoices},
    )


def _to_exempt_billing_page(org_id: str) -> RedirectResponse:
    return RedirectResponse(url=f"/orgs/{org_id}/billing/manage-agents", status_code=303)


# --- Signup ---------------------------------------------------------------------------------
# There is deliberately no self-service signup. Ondatrace is invite-only for design partners: an operator
# provisions every org and first user with `python -m webapp.cli provision-pilot`. The old /signup
# routes created an org, a user and a logged-in session for anyone who could reach the site, even
# after the signup page itself was removed, so they are gone rather than merely unlinked.


# --- Choosing agents + Checkout ------------------------------------------------------------

@router.get("/orgs/{org_id}/billing/choose-agents")
def choose_agents_form(
    org_id: str, request: Request, error: str | None = None, bundle: str | None = None,
    user=Depends(require_org_owner), conn=Depends(get_db),
):
    if destination := lite_setup_destination(conn, org_id):
        return RedirectResponse(url=destination, status_code=303)
    if exempt := _exempt_org(conn, org_id):
        return _exempt_billing_page(request, exempt, conn)
    plans = queries.list_agent_billing_plans(conn)
    # An optional ?bundle= quick-pick (Phase 49): reuses the existing seeded_agent_names
    # pre-checking mechanism verbatim, zero new form-handling logic. An unrecognized bundle key
    # falls back to the default empty set rather than erroring -- a bad/stale query param should
    # never break the page.
    seeded_agent_names = STARTER_BUNDLES.get(bundle, {}).get("agents", set())
    return templates.TemplateResponse(
        request, "choose_agents.html",
        {
            "org_id": org_id, "plans": plans, "error": error, "seeded_agent_names": seeded_agent_names,
            "bundles": STARTER_BUNDLES,
            # require_org_owner already guarantees this route's caller is an Owner -- explicit
            # here (not left undefined) since this template is shared with billing_setup_form,
            # where is_owner genuinely can be false.
            "is_owner": True, "blocked": False,
        },
    )


@router.get("/orgs/{org_id}/billing/setup")
def billing_setup_form(
    org_id: str, request: Request, blocked: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """The legacy-org path (Phase 40 decision 3): identical to choose-agents but pre-seeded from
    CURRENTLY ENABLED org_entitlements rather than starting from nothing -- same POST target, one
    code path total for "brand new signup" and "legacy org finally sets up billing".

    Deliberately require_org_access, not require_org_owner: this is where require_org_access's own
    BillingRequiredError redirects ANY member of a blocked org, not just its Owner -- everyone
    needs to be able to see WHY they're blocked. Only the actual submit action (choose_agents_
    submit, below) stays Owner-gated -- a non-owner can see this page but can't act on it.

    `blocked` is a query param, not proof of anything -- it only ever decides where the "?" mark
    came from. The BANNER itself is gated on the real org row, checked here, so a member of an
    already-paid-up or billing_exempt org can't see a false "billing not set up" message just by
    visiting this URL with ?blocked=1 tacked on (a security-review finding: the raw query param
    was previously trusted directly for the banner's own true/false state)."""
    if destination := lite_setup_destination(conn, org_id):
        return RedirectResponse(url=destination, status_code=303)
    if exempt := _exempt_org(conn, org_id):
        return _exempt_billing_page(request, exempt, conn)
    plans = queries.list_agent_billing_plans(conn)
    seeded_agent_names = queries.fetch_enabled_agent_names(conn, org_id)
    owner_row = conn.execute(
        "SELECT is_owner FROM user_orgs WHERE user_id = %s AND org_id = %s", (user["id"], org_id)
    ).fetchone()
    is_owner = user.get("is_operator") or (owner_row is not None and owner_row["is_owner"])
    org = conn.execute(
        "SELECT stripe_customer_id, legacy_grace_period_ends_at, billing_exempt FROM orgs WHERE id = %s",
        (org_id,),
    ).fetchone()
    grace_ends_at = org["legacy_grace_period_ends_at"] if org else None
    within_grace_period = grace_ends_at is not None and grace_ends_at > datetime.now(timezone.utc)
    really_blocked = bool(
        blocked and org is not None and org["stripe_customer_id"] is None
        and not org["billing_exempt"] and not within_grace_period
    )
    return templates.TemplateResponse(
        request, "choose_agents.html",
        {
            "org_id": org_id, "plans": plans, "error": None, "seeded_agent_names": seeded_agent_names,
            "blocked": really_blocked, "is_owner": is_owner,
        },
    )


@router.post("/orgs/{org_id}/billing/choose-agents")
async def choose_agents_submit(
    org_id: str, request: Request,
    user=Depends(require_org_owner), conn=Depends(get_db),
    stripe_client: StripeClient = Depends(get_stripe_client),
):
    if _exempt_org(conn, org_id):
        return _to_exempt_billing_page(org_id)
    form_data = await request.form()
    selected_agent_names = form_data.getlist("agent_name")
    if not selected_agent_names:
        err = quote("Select at least one agent to continue.")
        return RedirectResponse(url=f"/orgs/{org_id}/billing/choose-agents?error={err}", status_code=303)

    plans_by_agent = queries.get_agent_billing_plans_by_name(conn)
    price_ids = [
        plans_by_agent[name]["stripe_price_id"] for name in selected_agent_names if name in plans_by_agent
    ]

    org = queries.get_org(conn, org_id)
    customer_id = org["stripe_customer_id"]
    if customer_id is None:
        customer_id = stripe_client.create_customer(user["email"], org_id)
        queries.set_org_stripe_customer(conn, org_id, customer_id)

    base = _base_url(request)
    checkout_url = stripe_client.create_checkout_session(
        customer_id, org_id, price_ids,
        success_url=f"{base}/orgs/{org_id}/billing/checkout-success",
        cancel_url=f"{base}/orgs/{org_id}/billing/checkout-cancel",
    )
    return RedirectResponse(url=checkout_url, status_code=303)


@router.get("/orgs/{org_id}/billing/checkout-success")
def checkout_success(org_id: str, request: Request, user=Depends(require_org_access)):
    """UX only -- authoritative for nothing. Entitlements are granted exclusively by the webhook
    handler below; a user manually navigating here without having paid gains no access."""
    return templates.TemplateResponse(request, "checkout_success.html", {"org_id": org_id})


@router.get("/orgs/{org_id}/billing/checkout-cancel")
def checkout_cancel(org_id: str, request: Request, user=Depends(require_org_access)):
    return RedirectResponse(url=f"/orgs/{org_id}/billing/choose-agents", status_code=303)


def _resolve_subscription_diff(
    subscription: dict, plans_by_agent: dict, to_add: set[str], to_remove: set[str],
) -> tuple[list[str], list[str]]:
    """Translates the requested agent-name diff into Stripe price/item ids. An agent in
    to_remove whose price isn't among the subscription's CURRENT items is deliberately skipped
    rather than erroring the whole request -- this is a real, expected drift case: our own
    org_entitlements row can say "enabled" while a since-changed Stripe subscription no longer
    carries that price (e.g. a previous partial modify_subscription_items call, or the webhook
    reconciliation hasn't caught up yet). There's nothing to remove in that case, so skipping is
    correct; it's surfaced here as an explicit, named step rather than an inline silent drop."""
    item_id_by_price_id = {item["price"]["id"]: item["id"] for item in subscription["items"]["data"]}
    add_price_ids = [plans_by_agent[name]["stripe_price_id"] for name in to_add if name in plans_by_agent]
    remove_item_ids = [
        item_id_by_price_id[plans_by_agent[name]["stripe_price_id"]]
        for name in to_remove
        if name in plans_by_agent and plans_by_agent[name]["stripe_price_id"] in item_id_by_price_id
    ]
    return add_price_ids, remove_item_ids


# --- Invoices for orgs billed by invoice ------------------------------------------------------
# Its own address on purpose: it stays open even when self-service purchasing is paused
# (pilot_scope "purchasing"), which closes manage-agents.

@router.get("/orgs/{org_id}/billing/invoices")
def org_invoices(org_id: str, request: Request, user=Depends(require_org_owner), conn=Depends(get_db)):
    if exempt := _exempt_org(conn, org_id):
        return _exempt_billing_page(request, exempt, conn)
    return RedirectResponse(url=f"/orgs/{org_id}/billing/manage-agents", status_code=303)


# --- Managing an existing subscription -----------------------------------------------------

@router.get("/orgs/{org_id}/billing/manage-agents")
def manage_agents_form(org_id: str, request: Request, user=Depends(require_org_owner), conn=Depends(get_db)):
    if exempt := _exempt_org(conn, org_id):
        return _exempt_billing_page(request, exempt, conn)
    plans = queries.list_agent_billing_plans(conn)
    enabled_agent_names = queries.fetch_enabled_agent_names(conn, org_id)
    return templates.TemplateResponse(
        request, "manage_agents.html",
        {"org_id": org_id, "plans": plans, "seeded_agent_names": enabled_agent_names},
    )


@router.post("/orgs/{org_id}/billing/manage-agents")
async def manage_agents_submit(
    org_id: str, request: Request,
    user=Depends(require_org_owner), conn=Depends(get_db),
    stripe_client: StripeClient = Depends(get_stripe_client),
):
    if _exempt_org(conn, org_id):
        return _to_exempt_billing_page(org_id)
    form_data = await request.form()
    selected_agent_names = set(form_data.getlist("agent_name"))

    org = queries.get_org(conn, org_id)
    subscription_id = org["stripe_subscription_id"]
    if subscription_id is None:
        raise HTTPException(status_code=400, detail="no active subscription for this organization")

    plans_by_agent = queries.get_agent_billing_plans_by_name(conn)
    currently_enabled = queries.fetch_enabled_agent_names(conn, org_id)

    to_add = selected_agent_names - currently_enabled
    to_remove = currently_enabled - selected_agent_names

    subscription = stripe_client.get_subscription(subscription_id)
    add_price_ids, remove_item_ids = _resolve_subscription_diff(
        subscription, plans_by_agent, to_add, to_remove
    )

    if add_price_ids or remove_item_ids:
        # Entitlements themselves are NOT updated here -- Stripe fires customer.subscription.updated
        # for this change, and the webhook's declarative reconciliation is the only place
        # entitlements ever actually change (mirrors the same accepted small race/lag as Checkout).
        stripe_client.modify_subscription_items(subscription_id, add_price_ids, remove_item_ids)

    return RedirectResponse(url=f"/orgs/{org_id}/billing/manage-agents", status_code=303)


@router.post("/orgs/{org_id}/billing/portal")
def billing_portal_redirect(
    org_id: str, request: Request,
    user=Depends(require_org_owner), conn=Depends(get_db),
    stripe_client: StripeClient = Depends(get_stripe_client),
):
    if _exempt_org(conn, org_id):
        return _to_exempt_billing_page(org_id)
    org = queries.get_org(conn, org_id)
    if org["stripe_customer_id"] is None:
        raise HTTPException(status_code=400, detail="no Stripe customer for this organization")
    return_url = f"{_base_url(request)}/orgs/{org_id}/billing/manage-agents"
    portal_url = stripe_client.create_billing_portal_session(org["stripe_customer_id"], return_url)
    return RedirectResponse(url=portal_url, status_code=303)


@router.post("/orgs/{org_id}/billing/move-up")
def move_up_a_tier(
    org_id: str, user=Depends(require_org_owner), conn=Depends(get_db),
    stripe_client: StripeClient = Depends(get_stripe_client),
):
    """Moves the team to the next team size: the AI agent and every add-on it has switch to that
    size's price. The webhook then confirms the change and raises the AI limits; plan_tier is set
    here too, so the seats are there as soon as the Owner is back on the members page."""
    from pmo_agents.billing import seats
    members_url = f"/orgs/{org_id}/members"
    status = seats.seat_status(conn, org_id)
    org = queries.get_org(conn, org_id)
    if status is None or status.next_tier is None or not org["stripe_subscription_id"]:
        return RedirectResponse(url=members_url, status_code=303)
    current, upgrade = status.tier.key, status.next_tier.key
    swaps = {}
    for item in stripe_client.get_subscription(org["stripe_subscription_id"])["items"]["data"]:
        for plan in billing_plans.PLANS:
            if plan.price_id(current) and item["price"]["id"] == plan.price_id(current) and plan.price_id(upgrade):
                swaps[item["id"]] = plan.price_id(upgrade)
    if not swaps:
        return RedirectResponse(url=members_url, status_code=303)
    try:
        stripe_client.change_subscription_prices(org["stripe_subscription_id"], swaps)
    except Exception:
        logger.exception("Couldn't move org %s up a tier", org_id)
        err = quote("We couldn't change your plan just now. Try again in a minute, or contact us.")
        return RedirectResponse(url=f"{members_url}?error={err}", status_code=303)
    conn.execute("UPDATE orgs SET plan_tier = %s WHERE id = %s", (upgrade, org_id))
    return RedirectResponse(url=members_url, status_code=303)


# --- Webhook --------------------------------------------------------------------------------

# past_due keeps access: Stripe is still retrying the card, and the owners have been emailed to update
# it. Access goes only when Stripe gives up and the subscription becomes unpaid or canceled, per the
# retry settings in the Stripe Dashboard (Billing > Revenue recovery).
_STATUSES_WITH_ACCESS = ("active", "trialing", "past_due")


def _reconcile_entitlements(conn, org_id: str, subscription_obj: dict) -> None:
    """The declarative core: recompute the FULL desired entitlement state from the subscription's
    CURRENT shape, rather than reacting to "what changed" -- customer.subscription.updated fires
    for reasons entirely unrelated to status/items too (proration, metadata edits, Stripe Tax),
    so a no-op-relevant event just re-grants/re-revokes exactly what already existed: harmless and
    idempotent by construction, immune to drift from event types this code didn't anticipate."""
    if _exempt_org(conn, org_id):
        return  # an exempt org's agents are set by the operator; its invoices never change them
    plans = queries.list_agent_billing_plans(conn)
    status = subscription_obj.get("status")
    active_price_ids = (
        {item["price"]["id"] for item in subscription_obj["items"]["data"]}
        if status in _STATUSES_WITH_ACCESS else set()  # unpaid, canceled, incomplete, paused
    )
    from pmo_agents.billing import design_partner
    if design_partner.is_active(conn, org_id):
        if not active_price_ids:
            return  # an old or cancelled subscription takes nothing away from a running design-partner term
        design_partner.paid_plan_took_over(conn, org_id)  # they subscribed: the subscription decides from here
    # The self-service agent and add-on prices (pmo_agents/billing/plans.py), then the older
    # per-agent prices. An entitlement stays on when either kind of price still grants it.
    granted, managed = billing_plans.entitlements_for_prices(active_price_ids)
    for plan in plans:
        managed.add(plan["agent_name"])
        if plan["stripe_price_id"] in active_price_ids:
            granted.add(plan["agent_name"])
    for agent_name in sorted(managed):
        if agent_name in granted:
            grant_entitlement(conn, org_id, agent_name)
        else:
            revoke_entitlement(conn, org_id, agent_name)
    # The team-size tier the team pays for.
    tier = billing_plans.tier_for_prices(active_price_ids)
    # The tier also caps how many people the team can have (pmo_agents/billing/seats.py). No tier
    # (a flat legacy price, or no access at all) means no cap.
    conn.execute("UPDATE orgs SET plan_tier = %s WHERE id = %s", (tier.key if tier else None, org_id))
    from pmo_agents.worker.limits import set_limits
    # Only organizations explicitly provisioned as Lite participate in this
    # transition. Legacy pilots/invoice customers keep their existing model.
    # Do not infer successful payment from Checkout return URLs.
    from pmo_agents.billing.lite_store import account_plan
    from pmo_agents.billing.lite_policy import AccountPlan
    existing_plan = account_plan(conn, org_id)
    if (existing_plan is None and billing_plans.solo_active(active_price_ids)
            and conn.execute("SELECT 1 FROM orgs WHERE id=%s AND NOT is_pilot", (org_id,)).fetchone()):
        # A signup that went straight to Checkout has no plan row yet; a Solo subscription gives it one.
        conn.execute("INSERT INTO org_account_plans(org_id, plan) VALUES (%s, 'free_individual') "
                     "ON CONFLICT (org_id) DO NOTHING", (org_id,))
        existing_plan = AccountPlan.LITE
    if existing_plan is not None:
        paid_core = bool(granted & billing_plans.CORE_AGENTS)
        if paid_core:
            next_plan = AccountPlan.TEAM
        elif billing_plans.solo_active(active_price_ids):
            next_plan = AccountPlan.SOLO
        else:
            next_plan = AccountPlan.LITE
        conn.execute(
            "UPDATE org_account_plans SET plan=%s, updated_at=now() WHERE org_id=%s",
            (next_plan.value, org_id),
        )
        if existing_plan == AccountPlan.LITE and next_plan == AccountPlan.TEAM:
            # Scheduled checks are what Team pays for, and Lite had them off. Only at the moment of
            # upgrading: an owner who later switches them off stays off through renewals.
            conn.execute("UPDATE orgs SET automation_enabled=true WHERE id=%s", (org_id,))
        if next_plan in (AccountPlan.LITE, AccountPlan.SOLO):
            # Preserve data (a downgrade closes no project) but stop scheduled paid work and model spending.
            conn.execute("UPDATE orgs SET automation_enabled=false WHERE id=%s", (org_id,))
            set_limits(conn, org_id, llm_calls_per_24h=0, monthly_budget_usd=0)
            return
    if tier is not None:
        # No plan funds model calls any more: reasoning runs on the person's own Claude.
        set_limits(conn, org_id, llm_calls_per_24h=0, monthly_budget_usd=0)


def _handle_checkout_completed(conn, session_obj: dict, ctx: "_WebhookContext") -> None:
    """Fetches the just-created subscription rather than granting straight from the Checkout
    Session's own line items, for two real reasons, not just convenience: (1) a
    checkout.session.completed webhook payload doesn't carry expanded line items -- Stripe's own
    documented pattern for this event is to fetch the subscription/line items in a follow-up API
    call; (2) reconciling against the subscription's actual current items (not the newly-purchased
    set alone) is what correctly handles a legacy org that deselects a previously-enabled agent
    while completing /billing/setup -- a plain "grant only what was just purchased" pass would
    leave that stale entitlement enabled until some later, unrelated subscription-change event.

    A merch purchase (Phase: merchandise) fires this IDENTICAL event type from a one-time
    mode="payment" Checkout Session, which carries no "subscription" field at all -- dispatched
    into its own branch FIRST, via the metadata.kind tag set at Checkout creation
    (webapp/routes/merch.py), so it never falls through into the org-subscription logic below."""
    metadata = session_obj.get("metadata") or {}
    if metadata.get("kind") == "merch_purchase":
        # A bank-debit style payment completes the session while still "unpaid"; the order is
        # created later, on checkout.session.async_payment_succeeded, or never if it fails.
        if session_obj.get("payment_status") != "unpaid":
            _handle_merch_checkout_completed(conn, session_obj, metadata)
        return

    org_id = session_obj.get("client_reference_id")
    subscription_id = session_obj.get("subscription")
    if org_id is None or subscription_id is None:
        return
    queries.set_org_stripe_subscription(conn, org_id, subscription_id)
    subscription = ctx.stripe_client.get_subscription(subscription_id)
    _reconcile_entitlements(conn, org_id, subscription)


def _handle_merch_checkout_completed(conn, session_obj: dict, metadata: dict) -> None:
    """user_id/product_key travel in metadata (set at Checkout creation) rather than reusing
    client_reference_id -- that field is already spoken for by the org-subscription flow above,
    and a merch purchaser is a user, not an org. Fails closed and silently: a malformed payload or
    a genuinely stale/no-longer-saved shipping address (create_purchase_order raises ValueError in
    either case) is swallowed here rather than propagated -- this handler must never turn a real
    Stripe payment into a 5xx that gets the whole webhook endpoint flagged/disabled; the order
    simply doesn't get created, same fail-closed instinct as every other real-world-consequence
    write in this app."""
    user_id = metadata.get("user_id")
    product_key = metadata.get("product_key")
    if user_id is None or product_key is None:
        return
    try:
        create_purchase_order(conn, user_id, product_key, session_obj.get("id", ""))
    except ValueError:
        pass


def _handle_subscription_change(conn, subscription_obj: dict, ctx: "_WebhookContext") -> None:
    org = queries.get_org_by_stripe_subscription_id(conn, subscription_obj["id"])
    if org is None:
        return  # not one of ours / already cleaned up
    _reconcile_entitlements(conn, str(org["id"]), subscription_obj)


def _invoice_subscription_id(invoice_obj: dict) -> str | None:
    """Since API version 2025-03-31 the subscription sits under parent.subscription_details;
    older versions put it at the top level."""
    parent = invoice_obj.get("parent") or {}
    details = parent.get("subscription_details") or {}
    return details.get("subscription") or invoice_obj.get("subscription")


def _org_for_invoice(conn, invoice_obj: dict) -> dict | None:
    subscription_id = _invoice_subscription_id(invoice_obj)
    org = queries.get_org_by_stripe_subscription_id(conn, subscription_id) if subscription_id else None
    if org is None and invoice_obj.get("customer"):
        org = queries.get_org_by_stripe_customer_id(conn, invoice_obj["customer"])
    return org


def _is_sent_invoice(invoice_obj: dict) -> bool:
    """An invoice the customer pays from Stripe's emailed invoice page (a paid pilot), as opposed
    to one charged automatically to a saved card."""
    return invoice_obj.get("collection_method") == "send_invoice"


def _record_invoice(conn, invoice_obj: dict, overdue: bool = False) -> dict | None:
    org = _org_for_invoice(conn, invoice_obj)
    if org is not None and _is_sent_invoice(invoice_obj):
        queries.upsert_org_invoice(conn, str(org["id"]), invoice_obj, overdue=overdue)
    return org


def _handle_invoice_status(conn, invoice_obj: dict, ctx: "_WebhookContext") -> None:
    _record_invoice(conn, invoice_obj)


def _handle_invoice_overdue(conn, invoice_obj: dict, ctx: "_WebhookContext") -> None:
    """Access stays on: the Ondatrace inbox is told and a person decides what to do."""
    org = _record_invoice(conn, invoice_obj, overdue=True)
    to_address = settings.notification_from_email
    if not to_address:
        return
    due = invoice_obj.get("due_date")
    due_text = datetime.fromtimestamp(due, tz=timezone.utc).strftime("%d %b %Y") if due else "unknown"
    amount = (invoice_obj.get("amount_remaining") or invoice_obj.get("amount_due") or 0) / 100
    ctx.email_sender.send(
        [to_address],
        f"Invoice overdue: {org['name'] if org else 'unmatched customer'}",
        "\n".join([
            f"Organization: {org['name'] if org else 'not matched'}",
            f"Invoice: {invoice_obj.get('number') or invoice_obj.get('id', '')}",
            f"Amount owed: {amount:.2f} {str(invoice_obj.get('currency', '')).upper()}",
            f"Was due: {due_text}",
            "",
            "Their access has not changed. Open the invoice in the Stripe Dashboard to follow up.",
        ]),
    )


def _handle_invoice_paid(conn, invoice_obj: dict, ctx: "_WebhookContext") -> None:
    """A renewal that went through, possibly after a failure. The subscription.updated event that
    follows normally restores access on its own; reconciling here too makes that independent of
    the order events arrive in."""
    subscription_id = _invoice_subscription_id(invoice_obj)
    org = _record_invoice(conn, invoice_obj)
    if org is None or subscription_id is None:
        return
    _reconcile_entitlements(conn, str(org["id"]), ctx.stripe_client.get_subscription(subscription_id))


def _handle_invoice_payment_failed(conn, invoice_obj: dict, ctx: "_WebhookContext") -> None:
    """Tells the org's owners right away. Access stays while Stripe retries (_STATUSES_WITH_ACCESS).
    Not for an emailed invoice: nothing was charged automatically, so there's no card to update."""
    org = _record_invoice(conn, invoice_obj)
    if org is None or _is_sent_invoice(invoice_obj):
        return
    owners = queries.list_org_owner_emails(conn, str(org["id"]))
    if not owners:
        return
    billing_url = f"{ctx.base_url}/orgs/{org['id']}/billing/manage-agents"
    ctx.email_sender.send(
        owners,
        "Your Ondatrace payment didn't go through",
        f"We couldn't take the latest payment for {org['name']}.\n\n"
        "Nothing has changed yet. Stripe will try the card again over the next few days. To keep "
        "your agents running, update your payment details here:\n\n"
        f"{billing_url}\n\n"
        "If you think this is a mistake, reply to this email.",
    )


_MONEY_AT_RISK_SUBJECTS = {
    "charge.refunded": "Stripe refund",
    "charge.dispute.created": "Stripe dispute opened",
    "radar.early_fraud_warning.created": "Stripe early fraud warning",
}


def _handle_money_at_risk(conn, obj: dict, ctx: "_WebhookContext", event_type: str) -> None:
    """Refunds, disputes and fraud warnings need a person to look, so they go to the Ondatrace
    inbox (notification_from_email) rather than the customer. Access is left alone: whether to
    cut it off is a judgment call. A dispute has a response deadline, shown in the Dashboard."""
    to_address = settings.notification_from_email
    if not to_address:
        return
    org = queries.get_org_by_stripe_customer_id(conn, obj["customer"]) if obj.get("customer") else None
    amount = obj.get("amount_refunded") if event_type == "charge.refunded" else obj.get("amount")
    lines = [
        f"Event: {event_type}",
        f"Stripe object: {obj.get('id', '')}",
        f"Charge: {obj.get('charge') or obj.get('id', '')}",
        f"Organization: {org['name'] if org else 'not matched'}",
    ]
    if amount is not None:
        lines.append(f"Amount: {amount / 100:.2f} {str(obj.get('currency', '')).upper()}")
    if event_type == "charge.dispute.created":
        lines.append(f"Reason: {obj.get('reason', '')}")
    lines.append("")
    lines.append("Open it in the Stripe Dashboard to respond.")
    ctx.email_sender.send([to_address], _MONEY_AT_RISK_SUBJECTS[event_type], "\n".join(lines))


def _money_at_risk(event_type: str):
    return lambda conn, obj, ctx: _handle_money_at_risk(conn, obj, ctx, event_type)


@dataclass
class _WebhookContext:
    stripe_client: StripeClient
    email_sender: EmailSender
    base_url: str


_HANDLERS = {
    "checkout.session.completed": _handle_checkout_completed,
    # Delayed payment methods: the session completed while "unpaid" and has now been paid.
    "checkout.session.async_payment_succeeded": _handle_checkout_completed,
    "customer.subscription.updated": _handle_subscription_change,
    "customer.subscription.deleted": _handle_subscription_change,
    "invoice.paid": _handle_invoice_paid,
    "invoice.payment_failed": _handle_invoice_payment_failed,
    "invoice.finalized": _handle_invoice_status,
    "invoice.voided": _handle_invoice_status,
    "invoice.marked_uncollectible": _handle_invoice_status,
    "invoice.overdue": _handle_invoice_overdue,
    "charge.refunded": _money_at_risk("charge.refunded"),
    "charge.dispute.created": _money_at_risk("charge.dispute.created"),
    "radar.early_fraud_warning.created": _money_at_risk("radar.early_fraud_warning.created"),
}


@router.post("/webhooks/stripe")
async def stripe_webhook(
    request: Request, conn=Depends(get_db), stripe_client: StripeClient = Depends(get_stripe_client),
    email_sender: EmailSender = Depends(get_email_sender),
):
    payload = await request.body()
    try:
        event = stripe_client.construct_webhook_event(payload, request.headers.get("stripe-signature", ""))
    except Exception:
        raise HTTPException(status_code=400, detail="invalid signature")

    event_id = event["id"]
    if queries.has_webhook_event_been_processed(conn, event_id):
        return {"status": "already processed"}  # 200 -- Stripe should NOT retry

    event_type = event["type"]
    handler = _HANDLERS.get(event_type)
    if handler:
        ctx = _WebhookContext(stripe_client, email_sender, _base_url(request))
        handler(conn, event["data"]["object"], ctx)
    # An unrecognized event type is a 200 no-op, NEVER a 400 -- Stripe's dashboard flags repeated
    # non-2xx responses and can eventually disable the endpoint; "don't handle this yet" isn't an error.

    queries.record_webhook_event(conn, event_id, event_type)
    return {"status": "ok"}
