"""Org-wide portfolio reads: deterministic setup-gap suggestions across every active project, and
the Health/Attention/Top-risks/Budget context the Portfolio page renders. Genuinely different
shape from webapp/queries/projects.py -- these are always org-wide, never keyed by one project."""

from __future__ import annotations

from datetime import date, datetime, timezone

from pmo_agents import agent_config
from pmo_agents.budget.tools import fetch_actual_spend_batch, fetch_budget_amounts_batch
from pmo_agents.portfolio_agent.aggregation import (
    BUCKETS,
    DEFAULT_THRESHOLDS as PORTFOLIO_DEFAULT_THRESHOLDS,
    classify_project_staleness,
    compute_portfolio_health,
)
from pmo_agents.portfolio_agent.tools import (
    fetch_latest_status_batch,
    fetch_prior_portfolio_report,
    get_active_projects,
)
from pmo_agents.resources.tools import fetch_time_entries
from pmo_agents.risk_agent.tools import fetch_tasks
from pmo_agents.status_agent.tools import fetch_milestones


def compute_optimization_suggestions(conn, org_id: str) -> list[dict]:
    """Deterministic "you haven't set this up yet" recommendations -- deliberately distinct from
    Today's own content, which is urgency-driven (a real risk/issue/pending approval). These are
    setup/configuration gaps: real, checkable facts about what a project hasn't turned on yet, not
    a judgment about whether the project is doing well. A project with zero tasks is excluded from
    every check here (there's nothing yet to track time/budget/milestones against -- "being
    scoped," per the user's own example, not a real gap to flag)."""
    projects = get_active_projects(conn, org_id)
    project_ids = [str(p["id"]) for p in projects]
    budget_batch = fetch_budget_amounts_batch(conn, project_ids)

    suggestions = []
    for p in projects:
        pid = str(p["id"])
        tasks = fetch_tasks(conn, pid)
        if not tasks:
            continue

        if budget_batch.get(pid) is None:
            suggestions.append({
                "project_id": pid, "project_name": p["project_name"],
                "text": "No budget is set yet -- add one to track spend against a real target.",
                "link": f"/orgs/{org_id}/projects/{pid}/resources",
            })
        if not fetch_time_entries(conn, pid):
            suggestions.append({
                "project_id": pid, "project_name": p["project_name"],
                "text": "No hours have been logged yet -- time tracking only works once someone starts logging.",
                "link": f"/orgs/{org_id}/projects/{pid}/resources",
            })
        if not fetch_milestones(conn, pid):
            suggestions.append({
                "project_id": pid, "project_name": p["project_name"],
                "text": "No milestones are scheduled yet -- add at least one for a clearer timeline.",
                "link": f"/orgs/{org_id}/projects/{pid}/schedule",
            })
    return suggestions


def fetch_portfolio_health_context(conn, org_id: str) -> dict:
    """Everything the Health/Attention/Top-risks/Budget section of the Portfolio page needs, in
    one call -- shared by portfolio.py's own /portfolio/health page (kept as its own standalone
    route, still fully functional for anyone with a direct link) AND schedule.py's main
    /orgs/{org_id}/portfolio landing page, which now renders this same content directly too (per
    the user's own "portfolio health should be merged with the main portfolio subtab, no need to
    click down one level" request) rather than duplicating this fetch logic in both route files.

    The per-project bucket breakdown is computed live (not read back from the persisted report) --
    run_portfolio_rollup computes this exact mapping itself but never persists it
    (portfolio_reports.portfolio_health only stores aggregate counts), and recomputing it here is
    cheap and always current rather than mixing a potentially-stale persisted count with a live
    project list.
    """
    report = fetch_prior_portfolio_report(conn, org_id)
    live_health = None
    health_projects_by_bucket: dict[str, list[dict]] = {b: [] for b in BUCKETS}
    if report is not None:
        active_projects = get_active_projects(conn, org_id)
        project_ids = [str(p["id"]) for p in active_projects]
        status_batch = fetch_latest_status_batch(conn, project_ids)
        now = datetime.now(timezone.utc)
        project_buckets = {}
        for p in active_projects:
            pid = str(p["id"])
            bucket, _meta = classify_project_staleness(status_batch.get(pid), now, PORTFOLIO_DEFAULT_THRESHOLDS)
            project_buckets[pid] = bucket
            health_projects_by_bucket[bucket].append({"id": pid, "project_name": p["project_name"]})
        live_health = compute_portfolio_health(project_buckets)
    return {
        "report": report, "buckets": BUCKETS, "live_health": live_health,
        "health_projects_by_bucket": health_projects_by_bucket,
    }


def fetch_portfolio_summary(
    conn, org_id: str, projects: list[dict], project_buckets: dict[str, str],
    pm_batch: dict, milestones_batch: dict, today: date, attention: dict[str, dict],
) -> dict:
    """The Portfolio page's summary: one row per active project (lead, health, the same open
    findings Today shows, budget against spend, due date) plus the headline totals above them.

    Health is the caller's live per-project bucket, so the table and the schedule chart agree.
    The due date is the project's own target date, else its latest milestone's. `attention` is
    AttentionView.summary_by_project() for the person looking, so counts never include what Today
    hides from them."""
    project_ids = [str(p["id"]) for p in projects]
    budget_batch = fetch_budget_amounts_batch(conn, project_ids)
    rate_config = agent_config.get_config(conn, "budget", "rate_thresholds", org_id) or {}
    spend_batch = fetch_actual_spend_batch(conn, project_ids, rate_config.get("default_hourly_rate", 100))
    targets = {}
    if project_ids:
        targets = {
            str(r["id"]): r["target_completion_date"]
            for r in conn.execute(
                "SELECT id, target_completion_date FROM projects WHERE id = ANY(%s::uuid[])", (project_ids,),
            ).fetchall()
        }

    rows = []
    for p in sorted(projects, key=lambda p: p["project_name"].lower()):
        pid = str(p["id"])
        budget = budget_batch.get(pid)
        spend = spend_batch.get(pid, {}).get("total_spend", 0) or 0
        due = _as_date(targets.get(pid))
        if due is None:
            milestone_dates = [_as_date(m.get("target_date")) for m in milestones_batch.get(pid, [])]
            milestone_dates = [d for d in milestone_dates if d]
            due = max(milestone_dates) if milestone_dates else None
        rows.append({
            "id": pid, "project_name": p["project_name"],
            "leads": pm_batch.get(pid) or [],
            "bucket": project_buckets.get(pid, "insufficient_data"),
            "attention": attention.get(pid),
            "budget": budget, "spend": spend,
            "pct_used": (spend / budget) if budget else None,
            "due": due, "days_left": (due - today).days if due else None,
        })

    budgets = [r["budget"] for r in rows if r["budget"] is not None]
    total_spend = sum(r["spend"] for r in rows)
    return {
        "rows": rows,
        "total_budget": sum(budgets) if budgets else None,
        "total_spend": total_spend,
        "with_findings": sum(1 for r in rows if r["attention"]),
        "needing_decision": sum(1 for r in rows if r["attention"] and r["attention"]["decision_needed"]),
        "on_track": sum(1 for r in rows if r["bucket"] == "on_track"),
    }


def _as_date(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        return None
