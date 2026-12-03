"""Getting Started's checklist/optimization-suggestions/signal-source/suggestions-inbox content
now all lives on /orgs/{org_id}/today (webapp/routes/daily_focus.py), per the user's own request
to combine Today, Getting Started, and Notifications into one page. This route stays only as a
redirect -- mirroring the exact precedent already set when Suggestions was folded into Getting
Started (suggestions_redirect below) -- since several existing links/tests still point here. The
POST actions (add a message, dismiss a suggestion) are unchanged, just redirecting to /today now
instead of back to this page.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db

router = APIRouter()


@router.get("/orgs/{org_id}/getting-started")
def getting_started_redirect(org_id: str):
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.get("/orgs/{org_id}/suggestions")
def suggestions_redirect(org_id: str):
    """Suggestions was merged into Getting Started, which is now itself merged into Today --
    kept as a redirect, not removed, since several existing links/tests still point here (e.g.
    the Slack signal-connector flow's own redirect targets)."""
    return RedirectResponse(url=f"/orgs/{org_id}/getting-started", status_code=303)


@router.post("/orgs/{org_id}/suggestions")
def add_inbox_message(
    org_id: str, request: Request, source: str = Form(...), author: str = Form(""), body: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    queries.insert_inbox_message(conn, org_id, source, author or None, body)
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/suggestions/{suggestion_id}/dismiss")
def dismiss_suggestion(
    org_id: str, suggestion_id: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    updated = queries.dismiss_project_suggestion(conn, org_id, suggestion_id, str(user["id"]))
    if not updated:
        raise HTTPException(status_code=404, detail="suggestion not found")
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)

