"""Review/approve/reject routes for task_update_log (Phase 30). No route here calls
run_task_update_scan -- scanning stays agent/CLI/Orchestrator-driven; this UI only reviews what
the agent already detected (same non-goal as every other review-queue page in this app).
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.gamification.points import record_activity
from pmo_agents.task_update_agent.tools import (
    apply_pending_task_update,
    fetch_pending_task_updates_with_milestone_impact,
    fetch_task_update_history,
    reject_pending_task_update,
)
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.mascot_quotes import task_updates_quote
from webapp.templating import templates

router = APIRouter()


def _list_url(org_id: str, project_id: str, error: str | None = None) -> str:
    url = f"/orgs/{org_id}/projects/{project_id}/task-updates"
    if error:
        url += f"?error={quote(error)}"
    return url


@router.get("/orgs/{org_id}/projects/{project_id}/task-updates")
def task_updates_view(
    org_id: str, project_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    pending = fetch_pending_task_updates_with_milestone_impact(conn, project_id)
    history = fetch_task_update_history(conn, project_id)
    quote = task_updates_quote(len(pending), bool(history))

    return templates.TemplateResponse(
        request, "task_updates.html",
        {
            "org_id": org_id, "active_nav": "projects", "project": project,
            "pending": pending, "history": history, "error": error, "quote": quote,
        },
    )


@router.post("/orgs/{org_id}/projects/{project_id}/task-updates/{log_id}/approve")
def approve_task_update_view(
    org_id: str, project_id: str, log_id: str, reviewed_by: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = apply_pending_task_update(conn, project_id, log_id, reviewed_by)
    if not result["applied"]:
        return RedirectResponse(_list_url(org_id, project_id, result["error"]), status_code=303)
    record_activity(conn, user["id"], org_id, "task_update_approved", detail=project_id)
    return RedirectResponse(_list_url(org_id, project_id), status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/task-updates/{log_id}/reject")
def reject_task_update_view(
    org_id: str, project_id: str, log_id: str, reviewed_by: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = reject_pending_task_update(conn, project_id, log_id, reviewed_by)
    if not result["rejected"]:
        return RedirectResponse(
            _list_url(org_id, project_id, "That suggestion could not be rejected (not found or already reviewed)."),
            status_code=303,
        )
    record_activity(conn, user["id"], org_id, "task_update_rejected", detail=project_id)
    return RedirectResponse(_list_url(org_id, project_id), status_code=303)
