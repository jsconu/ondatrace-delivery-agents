"""Project-scoped "Reports & Comms" page -- the project-level half of moving Comms Drafts out of
the org-wide nav and into the project it's actually about (the portfolio-level half lives in
portfolio.py). Lets a PM configure a per-project cadence/audience override (read by
orchestrator_agent.agent.run_scheduled_cycle) and generate a report on demand, alongside reviewing
this project's own drafts -- approve/reject/edit/send stay on the existing draft_id-scoped routes
in drafts.py, unchanged.
"""

from __future__ import annotations

from pmo_agents.llm_usage import AIUsageLimitError, ai_error_message

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.comms_agent.agent import run_comms_draft
from pmo_agents.entitlements import EntitlementError
from pmo_agents.status_agent.tools import fetch_prior_status
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db, get_llm_client
from webapp.templating import templates

router = APIRouter()

AUDIENCES = ["internal_team", "client_stakeholder", "executive", "escalation"]


@router.get("/orgs/{org_id}/projects/{project_id}/reports")
def project_reports_view(
    org_id: str, project_id: str, request: Request, approval_status: str | None = None,
    error: str | None = None, user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    drafts = queries.list_comms_drafts_for_project(conn, project_id, approval_status)
    return templates.TemplateResponse(
        request, "project_reports.html",
        {
            "org_id": org_id, "active_nav": "projects", "project": project, "drafts": drafts,
            "current_filter": approval_status, "audiences": AUDIENCES, "error": error,
        },
    )


@router.post("/orgs/{org_id}/projects/{project_id}/reports/settings")
def update_project_comms_settings_view(
    org_id: str, project_id: str, comms_cadence_days: str = Form(""), comms_default_audience: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    url = f"/orgs/{org_id}/projects/{project_id}/reports"
    cadence_days = int(comms_cadence_days) if comms_cadence_days.strip() else None
    audience = comms_default_audience or None
    result = queries.set_project_comms_settings(conn, project_id, cadence_days, audience)
    if not result["updated"]:
        url += f"?error={quote(result.get('error', 'Could not update report settings.'))}"
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/reports/generate")
def generate_project_report_view(
    org_id: str, project_id: str, audience: str = Form("internal_team"),
    user=Depends(require_org_access), conn=Depends(get_db), llm_client=Depends(get_llm_client),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    url = f"/orgs/{org_id}/projects/{project_id}/reports"
    status = fetch_prior_status(conn, project_id)
    source_refs = [{"source_type": "status", "source_id": str(status["id"])}] if status else []

    try:
        result = run_comms_draft(conn, org_id, source_refs, audience, llm_client=llm_client)
    except EntitlementError as exc:
        return RedirectResponse(url=f"{url}?error={quote(str(exc))}", status_code=303)
    except Exception as exc:
        return RedirectResponse(
            url=f"{url}?error={quote(ai_error_message(exc, 'Could not generate a report right now (the assistant may be temporarily unavailable). Please try again.'))}",
            status_code=303,
        )

    if not result.get("drafted", True):
        return RedirectResponse(
            url=f"{url}?error={quote('This project has no status report yet to base an update on -- run a scan first.')}",
            status_code=303,
        )
    return RedirectResponse(url=url, status_code=303)
