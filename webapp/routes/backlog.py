"""Read-only Backlog/BA view for one project. No route here calls run_initial_decomposition/
handle_inbound_request/run_grooming/resequence_and_persist -- refreshing/regrooming stays
agent/CLI-driven, matching Portfolio/Projects' own explicit non-goal (see projects.py).
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.backlog_ba.tools import (
    accept_deliverable,
    compute_health_summary,
    create_backlog_item_manual,
    fetch_backlog_items,
)
from pmo_agents.status_agent.tools import fetch_milestones
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/projects/{project_id}/backlog")
def backlog_view(
    org_id: str, project_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    items = fetch_backlog_items(conn, project_id)
    health = compute_health_summary(conn, project_id)
    open_decisions = queries.fetch_open_scope_decisions(conn, project_id)
    milestones = fetch_milestones(conn, project_id)

    return templates.TemplateResponse(
        request, "backlog.html",
        {
            "org_id": org_id, "active_nav": "projects", "project": project,
            "items": items, "health": health, "open_decisions": open_decisions,
            "milestones": milestones, "error": error,
        },
    )


@router.post("/orgs/{org_id}/projects/{project_id}/backlog/items")
def create_backlog_item_view(
    org_id: str, project_id: str, title: str = Form(...), item_type: str = Form(...),
    scope_fit: str = Form(...), effort_estimate: str = Form("unestimated"),
    description: str | None = Form(None), customer_facing: bool = Form(False),
    linked_milestone_id: str | None = Form(None),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    create_backlog_item_manual(
        conn, project_id, title, item_type, scope_fit,
        effort_estimate=effort_estimate, description=description or None,
        customer_facing=customer_facing, linked_milestone_id=linked_milestone_id or None,
    )
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/backlog", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/backlog/{backlog_item_id}/accept")
def accept_deliverable_view(
    org_id: str, project_id: str, backlog_item_id: str, accepted_by: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = accept_deliverable(conn, project_id, backlog_item_id, accepted_by)
    url = f"/orgs/{org_id}/projects/{project_id}/backlog"
    if not result["accepted"]:
        url += f"?error={quote('That item could not be accepted (not found, or not an epic-type deliverable).')}"
    else:
        url += "?deliverable_accepted=1"
    return RedirectResponse(url=url, status_code=303)
