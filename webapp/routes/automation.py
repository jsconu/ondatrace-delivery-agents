"""Owner-facing automation settings (Phase C: controls and visibility) -- pause/resume the
background worker for this org, set the timezone its schedules run in, and see the org's own
recent job_runs. The operator-facing view across every org is webapp/routes/admin_jobs.py.
"""

from __future__ import annotations

from datetime import datetime, time, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.plan import plan_for
from pmo_agents import analysis_window, usage_meter
from pmo_agents.billing import plans
from pmo_agents.billing.lite_policy import AccountPlan
from pmo_agents.billing.lite_store import account_plan
from pmo_agents.worker.health import find_run_problems
from pmo_agents.worker.jobs import build_catalog
from webapp import queries
from webapp.auth import require_org_admin, require_org_owner
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _automation_url(org_id: str, error: str | None = None) -> str:
    url = f"/orgs/{org_id}/automation"
    if error:
        url += f"?error={quote(error)}"
    return url


@router.get("/orgs/{org_id}/automation")
def automation_view(
    org_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_admin), conn=Depends(get_db),
):
    """Owners and Admins: Admins choose how often analysis runs; turning automation on or off and
    the timezone stay Owner-only (their routes enforce that too)."""
    org = queries.get_org(conn, org_id)
    if plan_for(conn, org_id).is_free:
        return templates.TemplateResponse(
            request, "lite_automation.html",
            {"org_id": org_id, "active_nav": "automation",
             "can_upgrade": bool(request.state.org_membership.get("is_owner") or user.get("is_operator"))
                            and bool(plans.tiers_on_sale())},
        )
    runs = queries.fetch_recent_job_runs_for_org(conn, org_id)
    problems = find_run_problems(conn, build_catalog(), datetime.now(timezone.utc), org_id=org_id)
    return templates.TemplateResponse(
        request, "org_automation.html",
        {"org_id": org_id, "active_nav": "automation", "org": org, "runs": runs, "problems": problems, "error": error,
         "is_owner": bool(request.state.org_membership.get("is_owner") or user.get("is_operator")),
         "analysis": analysis_window.status(conn, org_id, str(user["id"])),
         "estimates": analysis_window.monthly_estimates(conn, org_id),
         "usage": usage_meter.snapshot(conn, org_id, can_see_money=True),
         "refresh_estimate": analysis_window.estimate(conn, org_id)},
    )


@router.post("/orgs/{org_id}/automation/toggle")
def toggle_automation_view(
    org_id: str, enabled: str = Form(...), user=Depends(require_org_owner), conn=Depends(get_db),
):
    if enabled == "true":
        if plan_for(conn, org_id).is_free:
            raise HTTPException(status_code=403, detail="Automatic checks are part of Ondatrace Team.")
    queries.set_org_automation(conn, org_id, enabled == "true")
    return RedirectResponse(url=_automation_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/automation/analysis")
def set_analysis_schedule_view(
    org_id: str, mode: str = Form(...), at: str = Form("17:00"), morning: str = Form("07:00"),
    member_refresh: str | None = Form(None), user=Depends(require_org_admin), conn=Depends(get_db),
):
    """How often analysis runs, and whether members may refresh it themselves: an Admin decision,
    because both change what the organization spends."""
    try:
        evening, early = time.fromisoformat(at.strip() or "17:00"), time.fromisoformat(morning.strip() or "07:00")
    except ValueError:
        return RedirectResponse(url=_automation_url(org_id, "Enter times such as 07:00 and 17:00."), status_code=303)
    try:
        analysis_window.set_schedule(conn, org_id, mode, evening, early, member_refresh == "true")
    except ValueError as exc:
        return RedirectResponse(url=_automation_url(org_id, str(exc)), status_code=303)
    return RedirectResponse(url=_automation_url(org_id), status_code=303)


@router.post("/orgs/{org_id}/automation/timezone")
def set_automation_timezone_view(
    org_id: str, timezone: str = Form(...), user=Depends(require_org_owner), conn=Depends(get_db),
):
    timezone = timezone.strip()
    if not timezone:
        return RedirectResponse(url=_automation_url(org_id, "Enter a timezone."), status_code=303)
    try:
        queries.set_org_timezone(conn, org_id, timezone)
    except ValueError as exc:
        return RedirectResponse(url=_automation_url(org_id, str(exc)), status_code=303)
    return RedirectResponse(url=_automation_url(org_id), status_code=303)
