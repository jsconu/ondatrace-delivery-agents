"""Merchandise: browse/buy theme-matched items (Stripe Checkout, one-time payment), or claim one
free the first time you win a level's quest. Gamification is personal-only (no org-wide anything,
confirmed elsewhere in this codebase), so every real read/write here is keyed by user_id -- this
still lives under /orgs/{org_id}/merch only for nav consistency, the exact same shape Ranking
already uses for its own account-scoped data.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.billing.stripe_client import StripeClient
from pmo_agents.gamification.levels import THEME_DISPLAY, fetch_unlocked_level, get_or_assign_theme
from pmo_agents.merch.catalog import fetch_all_products, fetch_product, fetch_product_for_theme
from pmo_agents.merch.tools import (
    create_level_reward_order,
    fetch_orders_for_user,
    fetch_shipping_address,
    fetch_unclaimed_level_rewards,
    has_claimed_level_reward,
    set_shipping_address,
)
from webapp.auth import require_org_access
from webapp.deps import get_db, get_stripe_client, public_base_url
from webapp.templating import templates

router = APIRouter()


def _base_url(request: Request) -> str:
    return public_base_url(request)


@router.get("/orgs/{org_id}/merch")
def merch_store_view(
    org_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    products = fetch_all_products(conn)
    unclaimed = fetch_unclaimed_level_rewards(conn, user["id"])
    address = fetch_shipping_address(conn, user["id"])
    return templates.TemplateResponse(
        request, "merch_store.html",
        {
            "org_id": org_id, "active_nav": "merch", "products": products,
            "unclaimed_rewards": unclaimed, "has_address": address is not None, "error": error,
        },
    )


@router.get("/orgs/{org_id}/merch/orders")
def merch_orders_view(org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    orders = fetch_orders_for_user(conn, user["id"])
    return templates.TemplateResponse(
        request, "merch_orders.html", {"org_id": org_id, "active_nav": "merch", "orders": orders},
    )


@router.get("/orgs/{org_id}/merch/address")
def merch_address_form(org_id: str, request: Request, next: str | None = None, user=Depends(require_org_access), conn=Depends(get_db)):
    address = fetch_shipping_address(conn, user["id"])
    return templates.TemplateResponse(
        request, "merch_address.html", {"org_id": org_id, "active_nav": "merch", "address": address, "next": next},
    )


@router.post("/orgs/{org_id}/merch/address")
def merch_address_submit(
    org_id: str, name: str = Form(...), line1: str = Form(...), line2: str = Form(""),
    city: str = Form(...), state: str = Form(...), postal_code: str = Form(...), country: str = Form(...),
    next: str | None = Form(None), user=Depends(require_org_access), conn=Depends(get_db),
):
    set_shipping_address(conn, user["id"], name, line1, line2, city, state, postal_code, country)
    return RedirectResponse(url=next or f"/orgs/{org_id}/merch", status_code=303)


@router.post("/orgs/{org_id}/merch/checkout/{product_key}")
def merch_checkout_view(
    org_id: str, product_key: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db),
    stripe_client: StripeClient = Depends(get_stripe_client),
):
    product = fetch_product(conn, product_key)
    if product is None:
        raise HTTPException(status_code=404, detail="product not found")
    if fetch_shipping_address(conn, user["id"]) is None:
        next_path = f"/orgs/{org_id}/merch/checkout/{product_key}"
        return RedirectResponse(url=f"/orgs/{org_id}/merch/address?next={quote(next_path)}", status_code=303)

    base = _base_url(request)
    checkout_url = stripe_client.create_one_time_checkout_session(
        customer_email=user["email"], client_reference_id=user["id"], product_name=product["name"],
        unit_amount_cents=product["price_cents"],
        success_url=f"{base}/orgs/{org_id}/merch/checkout-success",
        cancel_url=f"{base}/orgs/{org_id}/merch",
        metadata={"kind": "merch_purchase", "user_id": user["id"], "product_key": product_key},
    )
    return RedirectResponse(url=checkout_url, status_code=303)


@router.get("/orgs/{org_id}/merch/checkout-success")
def merch_checkout_success_view(org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    return templates.TemplateResponse(
        request, "merch_checkout_success.html", {"org_id": org_id, "active_nav": "merch"},
    )


@router.get("/orgs/{org_id}/merch/claim/{level}")
def merch_claim_form(org_id: str, level: int, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    if level > fetch_unlocked_level(conn, user["id"]):
        return RedirectResponse(
            url=f"/orgs/{org_id}/merch?error={quote('You have not won that level yet.')}", status_code=303,
        )
    if has_claimed_level_reward(conn, user["id"], level):
        return RedirectResponse(url=f"/orgs/{org_id}/merch/orders", status_code=303)

    theme = get_or_assign_theme(conn, user["id"], level)
    product = fetch_product_for_theme(conn, theme)
    if product is None:
        return RedirectResponse(
            url=f"/orgs/{org_id}/merch?error={quote('No reward item is set up for this theme yet.')}",
            status_code=303,
        )
    address = fetch_shipping_address(conn, user["id"])
    return templates.TemplateResponse(
        request, "merch_claim.html",
        {
            "org_id": org_id, "active_nav": "merch", "level": level, "product": product,
            "theme_display": THEME_DISPLAY.get(theme), "address": address,
        },
    )


@router.post("/orgs/{org_id}/merch/claim/{level}")
def merch_claim_submit(org_id: str, level: int, user=Depends(require_org_access), conn=Depends(get_db)):
    if level > fetch_unlocked_level(conn, user["id"]):
        return RedirectResponse(
            url=f"/orgs/{org_id}/merch?error={quote('You have not won that level yet.')}", status_code=303,
        )
    theme = get_or_assign_theme(conn, user["id"], level)
    product = fetch_product_for_theme(conn, theme)
    if product is None:
        return RedirectResponse(
            url=f"/orgs/{org_id}/merch?error={quote('No reward item is set up for this theme yet.')}",
            status_code=303,
        )
    if fetch_shipping_address(conn, user["id"]) is None:
        next_path = f"/orgs/{org_id}/merch/claim/{level}"
        return RedirectResponse(url=f"/orgs/{org_id}/merch/address?next={quote(next_path)}", status_code=303)

    create_level_reward_order(conn, user["id"], product["key"], level)
    return RedirectResponse(url=f"/orgs/{org_id}/merch/orders", status_code=303)
