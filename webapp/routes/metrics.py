"""Custom metrics tracking web UI (Phase 38) -- the only webapp write path into
metric_definitions/metric_values. Deterministic CRUD, no agent run triggered (same non-goal as
every other dashboard page in this app).
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.metrics.tools import (
    create_metric_definition,
    create_metric_value,
    fetch_metric_definitions,
    fetch_metric_values,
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


@router.get("/orgs/{org_id}/projects/{project_id}/metrics")
def project_metrics_view(
    org_id: str, project_id: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    definitions = fetch_metric_definitions(conn, project_id)
    metrics = [
        {"definition": d, "recorded_values": fetch_metric_values(conn, str(d["id"]))}
        for d in definitions
    ]

    return templates.TemplateResponse(
        request, "metrics.html",
        {"org_id": org_id, "active_nav": "projects", "project": project, "metrics": metrics},
    )


@router.post("/orgs/{org_id}/projects/{project_id}/metrics/definitions")
def create_metric_definition_view(
    org_id: str, project_id: str,
    name: str = Form(...), unit: str | None = Form(None),
    target_value: float | None = Form(None), direction: str | None = Form(None),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    create_metric_definition(
        conn, project_id, name, unit or None, target_value, direction or None,
    )
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/metrics", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/metrics/{metric_id}/values")
def create_metric_value_view(
    org_id: str, project_id: str, metric_id: str,
    value: float = Form(...), recorded_date: str = Form(...), notes: str | None = Form(None),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    create_metric_value(conn, metric_id, value, _parse_date(recorded_date), notes or None)
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/metrics", status_code=303)
