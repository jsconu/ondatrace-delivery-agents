"""The project manager's weekly status draft and the leader's portfolio summary (pmo_agents/
weekly_status.py, docs/pilot-spec.md "Reports"). Read-only pages with a copy-ready text version."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents import pilot_setup, weekly_status
from pmo_agents.portfolio_agent.tools import get_active_projects
from webapp import queries
from webapp.report_drafts import build_report
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.org_access import attention_view
from webapp.routes.daily_focus import user_is_leader
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/projects/{project_id}/status-draft")
def project_report_draft(org_id: str, project_id: str, request: Request,
                         user=Depends(require_org_access), conn=Depends(get_db)):
    project = queries.fetch_project(conn, org_id, project_id)
    scope = request.state.today_scope
    if project is None or (scope["restricted"] and project_id not in scope["my_project_ids"]):
        raise HTTPException(status_code=404, detail="project not found")
    report = build_report(conn, org_id, [project_id], title=f"{project['project_name']} — Status report")
    return templates.TemplateResponse(request, "status_report_draft.html", {
        "org_id": org_id, "active_nav": "projects", "report": report,
        "back": f"/orgs/{org_id}/projects/{project_id}",
    })


@router.get("/orgs/{org_id}/portfolio/status-draft")
def portfolio_report_draft(org_id: str, request: Request,
                           user=Depends(require_org_access), conn=Depends(get_db)):
    # require_org_access enforces Portfolio access on this address.
    projects = get_active_projects(conn, org_id)
    report = build_report(conn, org_id, [str(p["id"]) for p in projects], title="Portfolio status report")
    return templates.TemplateResponse(request, "status_report_draft.html", {
        "org_id": org_id, "active_nav": "portfolio", "report": report,
        "back": f"/orgs/{org_id}/portfolio",
    })


@router.get("/orgs/{org_id}/status-draft")
def status_draft_view(org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    summary = weekly_status.pm_draft(conn, org_id, str(user["id"]))
    return templates.TemplateResponse(request, "weekly_status.html", {
        "org_id": org_id, "active_nav": "today", "mode": "pm", "summary": summary,
        "outcome": pilot_setup.outcome(conn, org_id),
        "text": weekly_status.as_text(summary, title="Status update"),
    })


@router.get("/orgs/{org_id}/portfolio-summary")
def portfolio_summary_view(org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    if not user_is_leader(request):
        return RedirectResponse(f"/orgs/{org_id}/status-draft", status_code=303)
    scope = request.state.today_scope
    summary = weekly_status.leader_summary(conn, org_id, attention_view(request, conn, org_id, user), scope["project_ids"])
    return templates.TemplateResponse(request, "weekly_status.html", {
        "org_id": org_id, "active_nav": "today", "mode": "leader", "summary": summary,
        "outcome": pilot_setup.outcome(conn, org_id),
        "text": weekly_status.as_text(summary, title="Portfolio summary"),
    })

