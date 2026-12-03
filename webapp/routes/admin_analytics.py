"""Operator-only usage/demographics/billing summary. Gated by require_operator, the same
admin-only mechanism Page Feedback (Phase 44) already established.
"""

from __future__ import annotations

from typing import Literal
from urllib.parse import urlencode
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import RedirectResponse

from pmo_agents.analytics import customers, owner_dashboard
from pmo_agents.analytics.site_visits import fetch_site_summary

from pmo_agents.analytics.tools import (
    fetch_attention_review_summary,
    fetch_billing_summary,
    fetch_demographics_summary,
    fetch_finding_quality,
    fetch_lite_funnel,
    fetch_pilot_event_summary,
    fetch_signal_classification_efficiency,
    fetch_usage_summary,
)
from webapp.auth import require_operator
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _directory_links(path, page, total, **filters):
    return {
        "previous_url": path + "?" + urlencode({**filters, "page": page - 1}) if page > 1 else None,
        "next_url": path + "?" + urlencode({**filters, "page": page + 1})
        if page * customers.PAGE_SIZE < total else None,
    }


@router.get("/admin")
def admin_home_view(request: Request, user=Depends(require_operator), conn=Depends(get_db)):
    return templates.TemplateResponse(
        request, "admin_home.html", {"user": user, "totals": owner_dashboard.totals(conn)},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/admin/customers")
def admin_customers_view(
    request: Request, q: str = Query(default="", max_length=200),
    view: Literal["people", "accounts"] = "people",
    page: int = Query(default=1, ge=1, le=100000),
    user=Depends(require_operator), conn=Depends(get_db),
):
    query = q.strip()
    fetch = customers.list_accounts if view == "accounts" else customers.list_customers
    directory = fetch(conn, query=query, page=page)
    return templates.TemplateResponse(
        request, "admin_customers.html",
        {"user": user, "query": query, "view": view, "page": page, "directory": directory,
         **_directory_links("/admin/customers", page, directory["total"], q=query, view=view)},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/admin/customers/people/{user_id}")
def admin_customer_detail_view(
    request: Request, user_id: UUID,
    user=Depends(require_operator), conn=Depends(get_db),
):
    detail = customers.customer_detail(conn, user_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Customer not found.")
    return templates.TemplateResponse(
        request, "admin_customer_detail.html", {"user": user, **detail},
        headers={"Cache-Control": "no-store"},
    )


@router.get("/admin/customers/accounts/{org_id}")
def admin_account_detail_view(
    request: Request, org_id: UUID, page: int = Query(default=1, ge=1, le=100000),
    user=Depends(require_operator), conn=Depends(get_db),
):
    detail = customers.account_detail(conn, org_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    roster = customers.account_members(conn, org_id, page=page)
    return templates.TemplateResponse(
        request, "admin_customer_detail.html",
        {"user": user, **detail, "roster": roster, "page": page,
         **_directory_links(f"/admin/customers/accounts/{org_id}", page, roster["total"])},
        headers={"Cache-Control": "no-store"},
    )


@router.post("/admin/customers/accounts/{org_id}/design-partner/start")
def admin_design_partner_start(org_id: UUID, user=Depends(require_operator), conn=Depends(get_db)):
    from pmo_agents.billing import design_partner
    try:
        design_partner.start(conn, org_id)
    except design_partner.NotEligible as exc:
        return RedirectResponse(f"/admin/customers/accounts/{org_id}?" + urlencode({"message": str(exc)}), status_code=303)
    return RedirectResponse(f"/admin/customers/accounts/{org_id}?" + urlencode(
        {"message": "Design-partner term started."}), status_code=303)


@router.post("/admin/customers/accounts/{org_id}/design-partner/end")
def admin_design_partner_end(org_id: UUID, user=Depends(require_operator), conn=Depends(get_db)):
    from pmo_agents.billing import design_partner
    ended = design_partner.end(conn, org_id)
    return RedirectResponse(f"/admin/customers/accounts/{org_id}?" + urlencode(
        {"message": "Term ended. The account is back on the free plan." if ended else "No term was running."}),
        status_code=303)


@router.get("/admin/analytics")
def admin_analytics_view(
    request: Request, days: int = 30, user=Depends(require_operator), conn=Depends(get_db),
):
    return templates.TemplateResponse(
        request, "admin_analytics.html",
        {
            "usage": fetch_usage_summary(conn, days=days),
            "attention": fetch_attention_review_summary(conn, days=days),
            "pilot": fetch_pilot_event_summary(conn, days=days),
            "signal_efficiency": fetch_signal_classification_efficiency(conn, days=days),
            "demographics": fetch_demographics_summary(conn),
            "billing": fetch_billing_summary(conn),
            "lite_funnel": fetch_lite_funnel(conn, days=days),
            "finding_quality": fetch_finding_quality(conn, days=days),
            "site": fetch_site_summary(conn, days=days),
        },
    )

