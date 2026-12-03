"""Manual resource/hours tracking web UI (Phase 36) -- the only webapp write path into
resource_allocations/time_entries. Deterministic CRUD, no agent run triggered (same non-goal as
every other dashboard page in this app).
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.budget.tools import (
    create_expense_entry,
    fetch_actual_spend,
    fetch_expense_entries,
    set_budget_amount,
)
from pmo_agents import agent_config
from pmo_agents.gamification.points import record_activity
from pmo_agents.resources.tools import (
    create_allocation,
    create_time_entry,
    fetch_allocations,
    fetch_time_entries,
)
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _parse_date(value: str | None):
    if not value:
        return None
    return date.fromisoformat(value)


@router.get("/orgs/{org_id}/projects/{project_id}/resources")
def project_resources_view(
    org_id: str, project_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    allocations = fetch_allocations(conn, project_id)
    time_entries = fetch_time_entries(conn, project_id)
    expense_entries = fetch_expense_entries(conn, project_id)
    rate_config = agent_config.get_config(conn, "budget", "rate_thresholds", org_id) or {}
    hourly_rate = rate_config.get("default_hourly_rate", 100)
    actual_spend = fetch_actual_spend(conn, project_id, hourly_rate)

    return templates.TemplateResponse(
        request, "resources.html",
        {
            "org_id": org_id, "active_nav": "projects", "project": project,
            "allocations": allocations, "time_entries": time_entries, "error": error,
            "expense_entries": expense_entries, "actual_spend": actual_spend,
        },
    )


@router.post("/orgs/{org_id}/projects/{project_id}/resources/allocations")
def create_allocation_view(
    org_id: str, project_id: str,
    person_name: str = Form(...), person_email: str = Form(""), hours_per_week: float = Form(...),
    start_date: str = Form(...), end_date: str | None = Form(None),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    try:
        create_allocation(
            conn, project_id, person_name, hours_per_week,
            _parse_date(start_date), _parse_date(end_date), person_email or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/resources", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/resources/time-entries")
def create_time_entry_view(
    org_id: str, project_id: str,
    person_name: str = Form(...), hours: float = Form(...), entry_date: str = Form(...),
    notes: str | None = Form(None),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    create_time_entry(conn, project_id, person_name, hours, _parse_date(entry_date), notes or None)
    record_activity(conn, user["id"], org_id, "time_logged", detail=project_id)
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/resources", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/resources/budget")
def set_budget_amount_view(
    org_id: str, project_id: str, budget_amount: float = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    is_first_budget = project["budget_amount"] is None
    set_budget_amount(conn, project_id, budget_amount)
    if is_first_budget:
        # Awarded once per project, the first time a budget is actually set -- never re-awarded on
        # a later edit of the same project's budget, so this can't be farmed by re-saving the same
        # value repeatedly.
        record_activity(conn, user["id"], org_id, "budget_set", detail=project_id)
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/resources", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/resources/expenses")
def create_expense_entry_view(
    org_id: str, project_id: str,
    description: str = Form(...), amount: float = Form(...), entry_date: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    create_expense_entry(conn, project_id, description, amount, _parse_date(entry_date))
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/resources", status_code=303)
