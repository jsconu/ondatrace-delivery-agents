"""Operator-only merchandise fulfillment queue -- lists every order, lets an operator submit one
to the print-on-demand vendor and mark it shipped once it's out the door. Gated by require_operator,
the same admin-only mechanism admin_feedback.py/admin_analytics.py already use.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from pmo_agents.merch.pod_client import PrintOnDemandClient
from pmo_agents.merch.tools import fetch_orders_for_admin, mark_order_shipped, submit_order_to_pod
from webapp.auth import require_operator
from webapp.deps import get_db, get_pod_client
from webapp.templating import templates

router = APIRouter()


@router.get("/admin/merch")
def admin_merch_view(
    request: Request, status: str | None = None, error: str | None = None,
    user=Depends(require_operator), conn=Depends(get_db),
):
    orders = fetch_orders_for_admin(conn, status=status)
    return templates.TemplateResponse(
        request, "admin_merch.html", {"orders": orders, "status_filter": status, "error": error},
    )


@router.post("/admin/merch/{order_id}/submit")
def admin_merch_submit_view(
    order_id: str, user=Depends(require_operator), conn=Depends(get_db),
    pod_client: PrintOnDemandClient = Depends(get_pod_client),
):
    result = submit_order_to_pod(conn, order_id, pod_client)
    if not result["submitted"]:
        return RedirectResponse(url=f"/admin/merch?error={quote(result.get('error', 'Submission failed.'))}", status_code=303)
    return RedirectResponse(url="/admin/merch", status_code=303)


@router.post("/admin/merch/{order_id}/ship")
def admin_merch_ship_view(order_id: str, user=Depends(require_operator), conn=Depends(get_db)):
    mark_order_shipped(conn, order_id)
    return RedirectResponse(url="/admin/merch", status_code=303)
