"""Sitewide page feedback (Phase 44): a feedback box in every page's footer (see base.html),
gated by plain get_current_user rather than require_terms_accepted -- a user who hasn't yet
accepted the current Terms of Use (and is therefore looking at /terms, which renders the same
footer) can still submit feedback without hitting a redirect loop. The review page,
/admin/feedback, is this app's first admin-only concept, gated by require_operator.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from pmo_agents import result_feedback
from webapp import queries
from webapp.auth import get_current_user, require_operator
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.post("/feedback")
def submit_feedback_view(
    request: Request, message: str = Form(...), page_path: str = Form(...),
    user=Depends(get_current_user), conn=Depends(get_db),
):
    message = message.strip()
    if message:
        queries.create_page_feedback(conn, user["id"], user["email"], page_path, message)
    return RedirectResponse(url=f"{page_path}?feedback_sent=1", status_code=303)


@router.get("/admin/feedback")
def list_feedback_view(
    request: Request, status: str | None = None,
    user=Depends(require_operator), conn=Depends(get_db),
):
    items = queries.list_page_feedback(conn, status=status)
    reports = result_feedback.list_reports(conn, status=status)
    return templates.TemplateResponse(
        request, "admin_feedback.html", {"items": items, "reports": reports, "status_filter": status},
    )


@router.post("/admin/feedback/{feedback_id}/reviewed")
def mark_feedback_reviewed_view(
    feedback_id: str, user=Depends(require_operator), conn=Depends(get_db),
):
    queries.mark_feedback_reviewed(conn, feedback_id)
    return RedirectResponse(url="/admin/feedback", status_code=303)


@router.post("/admin/feedback/results/{report_id}/reviewed")
def mark_result_report_reviewed_view(
    report_id: str, user=Depends(require_operator), conn=Depends(get_db),
):
    result_feedback.mark_reviewed(conn, report_id)
    return RedirectResponse(url="/admin/feedback", status_code=303)
