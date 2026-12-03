"""Native PPM schedule views (Phase 28): a project-level Gantt (waterfall) plus a read-only
portfolio-level rollup, and the minimal creation forms that populate them -- the only webapp write
path into tasks/task_dependencies/project_milestones. No route here calls run_status_check/
run_risk_scan or any agent entry point -- same read-only-refresh non-goal as every other dashboard
page in this app; task/milestone/dependency creation is deterministic CRUD, not agent output.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse

from pmo_agents.backlog_ba.tools import fetch_backlog_items
from pmo_agents.calendar_sync.base import CalendarClient
from pmo_agents.calendar_sync.tools import fetch_connections_for_user, push_project_milestones
from pmo_agents.docs_export.tools import fetch_connections_for_user as fetch_docs_connections_for_user
from pmo_agents.gamification.points import record_activity
from pmo_agents.notifications.tools import create_milestone_success_notification, list_org_member_emails
from pmo_agents.portfolio_agent.aggregation import DEFAULT_THRESHOLDS as PORTFOLIO_DEFAULT_THRESHOLDS
from pmo_agents.portfolio_agent.aggregation import classify_project_staleness
from pmo_agents.portfolio_agent.tools import fetch_latest_status_batch, fetch_tasks_batch, get_active_projects
from pmo_agents.risk_agent.tools import fetch_tasks
from pmo_agents.schedule.layout import compute_timeline_layout
from pmo_agents.schedule.plan_home import resolve_plan_home, set_task_flags, split_teams
from pmo_agents.schedule.tools import (
    create_dependency,
    create_milestone,
    create_task,
    create_tasks_bulk,
    fetch_org_tasks_for_picker,
    set_task_parent,
    update_milestone_status,
)
from pmo_agents.status_agent.rubric import DEFAULT_THRESHOLDS as STATUS_DEFAULT_THRESHOLDS
from webapp import queries
from webapp.schedule_view import build_schedule_view

# Backlog/BA's own vocabulary (epic/story/task, confirmed_in_scope/needs_stakeholder_decision/
# out_of_scope) is precise PM terminology, correct for that agent's own page -- but this dropdown
# is the one place a non-PM user encounters it out of context, with no surrounding page explaining
# what the words mean. Translated to plain language here, at the presentation edge, rather than
# renaming the underlying enum values Backlog/BA and its own page still rely on.
_PLAIN_TYPE_LABELS = {"epic": "Large initiative", "story": "Feature", "task": "Small task"}


def _backlog_item_options(backlog_items: list[dict]) -> list[dict]:
    return [
        {
            "id": item["id"],
            "label": f'{_PLAIN_TYPE_LABELS.get(item["type"], item["type"] or "Item")}: {item["title"]}',
        }
        for item in backlog_items
    ]
from webapp.auth import require_org_access
from webapp.deps import get_db, get_email_sender, get_google_calendar_client, get_microsoft_calendar_client
from webapp.org_access import attention_view
from webapp.templating import templates
from webapp.work_overview import HEALTH_LABELS, project_snapshots

router = APIRouter()


def _parse_date(value: str | None):
    if not value:
        return None
    return date.fromisoformat(value)


def _portfolio_project_rows(
    projects: list[dict], tasks_batch: dict, status_batch: dict, milestones_batch: dict,
    pm_batch: dict, now,
) -> tuple[list[dict], dict[str, str]]:
    """One row per active project. A project's bar spans the earliest-to-latest date across ALL
    of its own tasks (planned_start_date and due_date pooled together) -- a single solid bar for
    the whole project, not one bar per task, since this is a portfolio-level rollup. A project
    with no dated tasks gets no bar at all (still listed, via markers if it has milestones, or via
    unscheduled_rows if it has neither -- compute_timeline_layout's own existing behavior, no new
    code needed for that half). Returns (rows, project_buckets) -- project_buckets is the
    per-project status classification, reused by the caller to build the live Health breakdown on
    this same page pass without a second DB round trip."""
    rows = []
    project_buckets: dict[str, str] = {}
    for p in projects:
        pid = str(p["id"])
        pm_names = pm_batch.get(pid) or []
        label = p["project_name"]
        if pm_names:
            label = f"{label} ({', '.join(pm_names)})"

        bucket, _meta = classify_project_staleness(status_batch.get(pid), now, PORTFOLIO_DEFAULT_THRESHOLDS)
        project_buckets[pid] = bucket

        project_tasks = tasks_batch.get(pid) or []
        task_dates = [
            d for t in project_tasks for d in (t.get("planned_start_date"), t.get("due_date")) if d
        ]
        bars = []
        if task_dates:
            range_start, range_end = min(task_dates), max(task_dates)
            bars.append({
                # "start"/"end" drive compute_timeline_layout's own positioning math and are
                # stripped from its output -- range_start/range_end are the SAME two dates kept
                # under different keys so the template can still show them after positioning.
                "start": range_start, "end": range_end,
                "range_start": range_start, "range_end": range_end,
                "status": bucket, "css_status": bucket,
                "owner": ", ".join(pm_names) if pm_names else "Unassigned",
            })

        rows.append({
            "label": label,
            "row_data": {"id": pid, "kind": "project", "status": bucket},
            "bars": bars,
            "markers": [
                {"date": m.get("target_date"), "status": m.get("status") or "planned", "name": m.get("name")}
                for m in milestones_batch.get(pid, [])
            ],
        })
    return rows, project_buckets


@router.get("/orgs/{org_id}/projects/{project_id}/schedule")
def project_schedule_view(
    org_id: str, project_id: str, request: Request, error: str | None = None,
    detail: str = "high", view: str = "gantt", opened: str | None = Query(None, alias="open"),
    closed: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    schedule = build_schedule_view(
        conn, org_id, project_id, str(user["id"]), base_path=f"/orgs/{org_id}/projects/{project_id}/schedule",
        detail=detail, view=view, opened=opened, closed=closed,
    )
    backlog_items = fetch_backlog_items(conn, project_id)

    return templates.TemplateResponse(
        request, "schedule.html",
        {
            "org_id": org_id, "active_nav": "projects", "project": project,
            "tasks": fetch_tasks(conn, project_id),
            "backlog_item_options": _backlog_item_options(backlog_items),
            "org_tasks": fetch_org_tasks_for_picker(conn, org_id), "error": error,
            "calendar_connections": fetch_connections_for_user(conn, user["id"]),
            "plan_home": resolve_plan_home(conn, project_id),
            "org_members": queries.list_org_members(conn, org_id),
            "flags_editable": True, "current_user_id": str(user["id"]),
            "schedule": schedule, **schedule,
        },
    )


@router.post("/orgs/{org_id}/projects/{project_id}/schedule/tasks/{task_id}/parent")
def set_task_parent_view(
    org_id: str, project_id: str, task_id: str, parent_id: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Move a line under another line (a phase or deliverable), or back to the top level."""
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    result = set_task_parent(conn, project_id, task_id, parent_id or None)
    url = f"/orgs/{org_id}/projects/{project_id}/schedule?detail=all"
    if not result["updated"]:
        return RedirectResponse(url=f"{url}&error={quote(result['error'])}", status_code=303)
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/schedule/tasks/{task_id}/flags")
def set_task_flags_view(
    org_id: str, project_id: str, task_id: str,
    only_in_ondatrace: str | None = Form(None), critical_path: str | None = Form(None),
    hidden_from_user_ids: list[str] = Form([]), hidden_from_teams: str | None = Form(None),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Say what's true about a line: only in Ondatrace, could affect the critical path, who can't see it."""
    if queries.fetch_project(conn, org_id, project_id) is None:
        raise HTTPException(status_code=404, detail="project not found")
    if conn.execute("SELECT 1 FROM tasks WHERE id = %s AND project_id = %s", (task_id, project_id)).fetchone() is None:
        raise HTTPException(status_code=404, detail="task not found")
    set_task_flags(
        conn, org_id, project_id, task_id, only_in_ondatrace=only_in_ondatrace is not None,
        critical_path=critical_path is not None, hidden_from_user_ids=hidden_from_user_ids,
        hidden_from_teams=split_teams(hidden_from_teams),
    )
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/schedule?detail=all", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/schedule/tasks")
def create_task_view(
    org_id: str, project_id: str,
    title: str = Form(...), owner: str | None = Form(None), status: str = Form("not_started"),
    due_date: str | None = Form(None), planned_start_date: str | None = Form(None),
    backlog_item_id: str | None = Form(None), parent_id: str | None = Form(None),
    only_in_ondatrace: str | None = Form(None), critical_path: str | None = Form(None),
    hidden_from_user_ids: list[str] = Form([]), hidden_from_teams: str | None = Form(None),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    task_id = create_task(
        conn, project_id, title, owner=owner or None, status=status,
        due_date=_parse_date(due_date), planned_start_date=_parse_date(planned_start_date),
        backlog_item_id=backlog_item_id or None,
    )
    # What the person says about it: only here (the box is ticked by default when the plan lives in
    # another tool), could affect the critical path, and who can't see it (plan_home.py).
    set_task_flags(
        conn, org_id, project_id, task_id, only_in_ondatrace=only_in_ondatrace is not None,
        critical_path=critical_path is not None, hidden_from_user_ids=hidden_from_user_ids,
        hidden_from_teams=split_teams(hidden_from_teams),
    )
    url = f"/orgs/{org_id}/projects/{project_id}/schedule"
    if parent_id:
        result = set_task_parent(conn, project_id, task_id, parent_id)
        if not result["updated"]:
            return RedirectResponse(url=f"{url}?error={quote('Added at the top level. ' + result['error'])}", status_code=303)
        url += "?detail=all"
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/schedule/tasks/bulk")
async def create_tasks_bulk_view(
    org_id: str, project_id: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Raw request.form() access, not typed Form(...) params -- FastAPI's typed form parameters
    can't express a variable-length repeated field, the same reason billing.py's own
    choose_agents_submit/manage_agents_submit already reach for this escape hatch (Phase 40)."""
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    form = await request.form()
    titles = form.getlist("title[]")
    owners = form.getlist("owner[]")
    statuses = form.getlist("status[]")
    starts = form.getlist("planned_start_date[]")
    dues = form.getlist("due_date[]")

    rows = [
        {
            "title": titles[i],
            "owner": owners[i] if i < len(owners) else None,
            "status": statuses[i] if i < len(statuses) else None,
            "planned_start_date": _parse_date(starts[i]) if i < len(starts) and starts[i] else None,
            "due_date": _parse_date(dues[i]) if i < len(dues) and dues[i] else None,
        }
        for i in range(len(titles))
    ]
    # Lines added in bulk while the plan lives elsewhere are only here until someone says otherwise.
    create_tasks_bulk(conn, project_id, rows, only_in_ondatrace=resolve_plan_home(conn, project_id)["key"] != "ondatrace")
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/schedule", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/schedule/milestones")
def create_milestone_view(
    org_id: str, project_id: str,
    name: str = Form(...), target_date: str | None = Form(None), owner: str | None = Form(None),
    status: str = Form("planned"),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    create_milestone(conn, project_id, name, target_date=_parse_date(target_date), owner=owner or None, status=status)
    record_activity(conn, user["id"], org_id, "milestone_created", detail=project_id)
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/schedule", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/schedule/milestones/{milestone_id}/status")
def update_milestone_status_view(
    org_id: str, project_id: str, milestone_id: str, status: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db), email_sender=Depends(get_email_sender),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = update_milestone_status(conn, project_id, milestone_id, status)
    url = f"/orgs/{org_id}/projects/{project_id}/schedule"
    if not result["updated"]:
        url += f"?error={quote(result['error'])}"
        return RedirectResponse(url=url, status_code=303)

    done_statuses = STATUS_DEFAULT_THRESHOLDS["milestone_done_statuses"]
    if status in done_statuses and result["old_status"] not in done_statuses:
        notification = create_milestone_success_notification(
            conn, org_id, project_id, {"id": milestone_id, "name": result["name"]}
        )
        if notification["created"]:
            email_sender.send(
                list_org_member_emails(conn, org_id), notification["title"], notification["body"],
            )
        url += "?milestone_completed=1"
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/schedule/sync-calendar")
def sync_milestones_to_calendar_view(
    org_id: str, project_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
    google_calendar_client: CalendarClient = Depends(get_google_calendar_client),
    microsoft_calendar_client: CalendarClient = Depends(get_microsoft_calendar_client),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    url = f"/orgs/{org_id}/projects/{project_id}/schedule"
    if not fetch_connections_for_user(conn, user["id"]):
        return RedirectResponse(
            url=url + f"?error={quote('Connect a calendar first.')}", status_code=303,
        )

    result = push_project_milestones(
        conn, user["id"], project_id,
        {"google": google_calendar_client, "microsoft": microsoft_calendar_client},
    )
    record_activity(conn, user["id"], org_id, "milestones_synced_to_calendar", detail=project_id)
    total = result["pushed"] + result["updated"]
    return RedirectResponse(url=url + f"?calendar_synced={total}", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/schedule/dependencies")
def create_dependency_view(
    org_id: str, project_id: str, task_id: str = Form(...), depends_on_task_id: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = create_dependency(conn, org_id, task_id, depends_on_task_id)
    url = f"/orgs/{org_id}/projects/{project_id}/schedule"
    if not result["created"]:
        url += f"?error={quote(result['error'])}"
    return RedirectResponse(url=url, status_code=303)


@router.get("/orgs/{org_id}/portfolio")
def portfolio_schedule_view(
    org_id: str, request: Request, error: str | None = None, doc_exported: str | None = None,
    q: str = "", health: str = "",
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """The org-nav's own "Portfolio" link target -- the Gantt schedule is what a PM actually
    wants first when checking on the portfolio, so it's the default landing page. This page also
    renders the Health/Attention/Top-risks/Budget content directly (via the same
    webapp.queries.fetch_portfolio_health_context the standalone /portfolio/health page uses) so
    there's no need to click down a level to see it -- that page still exists as a direct-linkable
    alternative, it just isn't the only way to reach this content anymore."""
    projects = get_active_projects(conn, org_id)
    total_projects = len(projects)
    snapshots = project_snapshots(conn, org_id, [str(p["id"]) for p in projects])
    q = q.strip()[:120]
    health = health if health in HEALTH_LABELS else ""
    projects = [p for p in projects
                if (not q or q.casefold() in (p["project_name"] + " " + " ".join(snapshots[str(p["id"])]["leads"])).casefold())
                and (not health or snapshots[str(p["id"])]["bucket"] == health)]
    project_ids = [str(p["id"]) for p in projects]
    milestones_batch = queries.fetch_milestones_batch(conn, project_ids)
    pm_batch = queries.fetch_project_managers_batch(conn, project_ids)
    tasks_batch = fetch_tasks_batch(conn, project_ids)
    status_batch = fetch_latest_status_batch(conn, project_ids)

    rows, project_buckets = _portfolio_project_rows(
        projects, tasks_batch, status_batch, milestones_batch, pm_batch, datetime.now(timezone.utc),
    )
    layout = compute_timeline_layout(rows)
    summary = queries.fetch_portfolio_summary(
        conn, org_id, projects, project_buckets, pm_batch, milestones_batch, datetime.now(timezone.utc).date(),
        attention_view(request, conn, org_id, user).summary_by_project(),
    )
    for row in summary["rows"]:
        row["facts"] = snapshots[row["id"]]
    summary["needs_update"] = sum(snapshots[pid]["needs_update"] for pid in project_ids)

    return templates.TemplateResponse(
        request, "portfolio_schedule.html",
        {
            "org_id": org_id, "active_nav": "portfolio", "layout": layout, "summary": summary,
            "projects": projects, "milestones_batch": milestones_batch, "pm_batch": pm_batch,
            "project_buckets": project_buckets,
            "q": q, "health": health, "health_options": HEALTH_LABELS, "total_projects": total_projects,
            **queries.fetch_portfolio_health_context(conn, org_id),
            "docs_connections": fetch_docs_connections_for_user(conn, user["id"]),
            "error": error, "doc_exported": doc_exported,
        },
    )

