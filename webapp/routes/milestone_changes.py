"""Review/approve/reject routes for milestone_change_requests (Phase 33). No route here calls
run_initial_decomposition/handle_inbound_request/run_grooming -- scanning stays agent/CLI-driven;
this UI only reviews what Backlog/BA already queued (same non-goal as every other review-queue
page in this app).
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.backlog_ba.change_control import (
    apply_pending_milestone_change,
    fetch_milestone_change_history,
    fetch_pending_milestone_changes,
    reject_pending_milestone_change,
)
from pmo_agents.gamification.points import record_activity
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _list_url(org_id: str, project_id: str, error: str | None = None) -> str:
    url = f"/orgs/{org_id}/projects/{project_id}/change-requests"
    if error:
        url += f"?error={quote(error)}"
    return url


@router.get("/orgs/{org_id}/projects/{project_id}/change-requests")
def milestone_changes_view(
    org_id: str, project_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    pending = fetch_pending_milestone_changes(conn, project_id)
    history = fetch_milestone_change_history(conn, project_id)

    return templates.TemplateResponse(
        request, "milestone_changes.html",
        {
            "org_id": org_id, "active_nav": "projects", "project": project,
            "pending": pending, "history": history, "error": error,
        },
    )


@router.post("/orgs/{org_id}/projects/{project_id}/change-requests/{request_id}/approve")
def approve_milestone_change_view(
    org_id: str, project_id: str, request_id: str, reviewed_by: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = apply_pending_milestone_change(conn, project_id, request_id, reviewed_by)
    if not result["applied"]:
        return RedirectResponse(_list_url(org_id, project_id, result["error"]), status_code=303)
    record_activity(conn, user["id"], org_id, "milestone_change_approved", detail=project_id)
    return RedirectResponse(_list_url(org_id, project_id), status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/change-requests/{request_id}/reject")
def reject_milestone_change_view(
    org_id: str, project_id: str, request_id: str, reviewed_by: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = reject_pending_milestone_change(conn, project_id, request_id, reviewed_by)
    if not result["rejected"]:
        return RedirectResponse(
            _list_url(org_id, project_id, "That request could not be rejected (not found or already reviewed)."),
            status_code=303,
        )
    record_activity(conn, user["id"], org_id, "milestone_change_rejected", detail=project_id)
    return RedirectResponse(_list_url(org_id, project_id), status_code=303)
