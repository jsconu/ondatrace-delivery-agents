"""Operator-only view of the background worker's activity across every org -- recent runs,
failures, and which orgs actually have automation switched on. Gated by require_operator, the
same admin-only mechanism admin_feedback.py/admin_analytics.py/admin_merch.py already use.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from pmo_agents import llm_usage
from pmo_agents.worker.limits import llm_call_limit, monthly_budget_usd
from webapp import queries
from webapp.auth import require_operator
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/admin/jobs")
def admin_jobs_view(
    request: Request, status: str | None = None, user=Depends(require_operator), conn=Depends(get_db),
):
    return templates.TemplateResponse(
        request, "admin_jobs.html",
        {
            "orgs": queries.fetch_automation_status_by_org(conn),
            "ai_usage": [
                {**u, "daily_cap": llm_call_limit(conn, u["org_id"]), "budget": monthly_budget_usd(conn, u["org_id"])}
                for u in llm_usage.usage_by_org(conn, days=30)
            ],
            "failures": queries.fetch_job_run_failure_counts(conn),
            "runs": queries.fetch_recent_job_runs(conn, status=status),
            "status_filter": status,
        },
    )
