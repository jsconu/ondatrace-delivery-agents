"""Per-account analytics opt-out toggle. Unlike theme/text-size/send-mode (pure client cookies),
this is a DB column on users (analytics_opt_out) since tracking itself happens server-side, keyed
by account, and needs to follow the user across devices/browsers, not just one client.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form
from fastapi.responses import RedirectResponse

from pmo_agents.analytics.tools import set_analytics_opt_out
from webapp.auth import get_current_user
from webapp.deps import get_db

router = APIRouter()


@router.post("/analytics-opt-out")
def set_analytics_opt_out_view(
    opt_out: str = Form(...), next: str = Form("/orgs"),
    user=Depends(get_current_user), conn=Depends(get_db),
):
    set_analytics_opt_out(conn, user["id"], opt_out == "true")
    return RedirectResponse(url=next, status_code=303)
