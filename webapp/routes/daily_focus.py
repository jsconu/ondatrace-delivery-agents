"""The "Today" page: the single home-base destination for "what should I look at / work on." Now
merges what used to be three separate nav destinations -- Today's own attention-needed focus
items, Getting Started's checklist/optimization-suggestions/signal-source/suggestions-inbox, and
the Notifications review queue -- into one page, per the user's own request. The old routes
(/getting-started, /notifications) still exist as real GET handlers, but now just redirect here
(mirroring the exact precedent already set when Suggestions was folded into Getting Started:
suggestions_redirect in getting_started.py) -- their own POST actions (dismiss suggestion, mark
notification read, add inbox message, etc.) are unchanged and still redirect back to /today.

No route here triggers a new agent run -- reuses already-stored data everywhere, same non-goal as
every other dashboard page in this app.

Sources (sources_page.py), an item's page and its actions (attention_actions.py) and work discovery
(discovery.py) were split out of this file on 2026-10-12; their routes are unchanged.
"""

from __future__ import annotations


from datetime import date, datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents import jira_import, today_scan
from pmo_agents.backlog_ba.change_control import fetch_pending_milestone_changes
from pmo_agents.docs_export.tools import fetch_connections_for_user as fetch_docs_connections_for_user
from pmo_agents.notifications.tools import fetch_notifications
from pmo_agents import guidance
from pmo_agents.portfolio_intelligence.attention import (
    ATTENTION_KIND_LABELS,
)
from pmo_agents import pilot_setup, pilot_time
from pmo_agents.project_members import FOCUS_OPTIONS, set_today_focus, shows_per_source
from pmo_agents.portfolio_intelligence import personal_follow_ups
from pmo_agents.lite_setup import lite_setup_state
from pmo_agents.setup_nudges import setup_nudges
from pmo_agents.schedule.plan_home import fetch_hidden_critical_work, group_by_project
from pmo_agents.schedule.upcoming import fetch_upcoming_work, listed_task_ids
from pmo_agents.portfolio_agent.daily_focus import compute_daily_focus
from pmo_agents.portfolio_agent.tools import (
    fetch_open_issues_batch,
    fetch_open_risks_batch,
    fetch_prior_portfolio_report,
)
from pmo_agents.task_update_agent.tools import fetch_pending_task_updates
from pmo_agents.workspace_discovery import (
    fetch_candidate_evidence,
    fetch_discovery_review,
)
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import (
    get_db,
)
from webapp.org_access import attention_view
from webapp.role_suggestions import suggestion_for_role
from webapp.templating import templates


from webapp.today_context import (
    add_tool_updates, analysis_context, org_zone, removed_notice, sources_context,
)

router = APIRouter()

_MAX_FOCUS_ITEMS = 5




def _sent_change(conn, org_id: str, change_id: str | None) -> dict | None:
    """The change just sent to a tool, for the note (and Undo) at the top of Today."""
    if not change_id:
        return None
    try:
        import uuid
        uuid.UUID(change_id)
    except ValueError:
        return None
    row = conn.execute("SELECT * FROM outbound_changes WHERE id = %s AND org_id = %s", (change_id, org_id)).fetchone()
    return dict(row) if row else None


@router.get("/orgs/{org_id}/today")
def today_view(
    org_id: str, request: Request, notification_status: str | None = None, error: str | None = None,
    doc_exported: str | None = None, removed: str | None = None, notice: str | None = None, sent: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    scope = request.state.today_scope
    removed_item = removed_notice(request, conn, org_id, removed, user)
    report = fetch_prior_portfolio_report(conn, org_id)
    focus_items: list[dict] = []
    if report:
        attention_needed = [
            item for item in (report.get("attention_needed") or [])
            if scope["project_ids"] is None or str(item["project_id"]) in scope["project_ids"]
        ][:_MAX_FOCUS_ITEMS]
        project_ids = [str(item["project_id"]) for item in attention_needed]
        open_risks = fetch_open_risks_batch(conn, project_ids)
        open_issues = fetch_open_issues_batch(conn, project_ids)
        # A small, bounded (<= 5) per-project loop -- not worth a new batch function for this few
        # projects; fetch_pending_task_updates/fetch_pending_milestone_changes are project-scoped only.
        pending_task_updates = {pid: fetch_pending_task_updates(conn, pid) for pid in project_ids}
        pending_milestone_changes = {pid: fetch_pending_milestone_changes(conn, pid) for pid in project_ids}
        focus_items = compute_daily_focus(
            attention_needed, open_risks, open_issues,
            pending_task_updates, pending_milestone_changes, max_items=_MAX_FOCUS_ITEMS,
        )

    experienced = queries.is_experienced_org(conn, org_id)

    # ---- merged from getting_started_view ----
    progress = queries.fetch_onboarding_progress(conn, org_id)
    # Source-first discovery must work before the org has a single Ondatrace project. Raw work-signal
    # suggestions remain an implementation detail; Today presents grouped candidate work instead.
    suggestions = queries.fetch_open_project_suggestions(conn, org_id, str(user["id"]))
    discovery = fetch_discovery_review(conn, org_id, str(user["id"]))
    for candidate in discovery["candidates"]:
        candidate["evidence"] = fetch_candidate_evidence(conn, org_id, str(candidate["id"]), str(user["id"]))
    discovery_projects = [
        dict(r) for r in conn.execute(
            "SELECT id, project_name FROM projects "
            "WHERE org_id = %s AND status IN ('draft', 'finalized') ORDER BY project_name",
            (org_id,),
        ).fetchall()
    ]
    sources = sources_context(conn, org_id, user)
    automation_enabled = bool((queries.get_org(conn, org_id) or {}).get("automation_enabled"))
    signal_connectors = sources["signal_connectors"]
    calendar_connections = sources["calendar_connections"]
    email_connections = sources["email_connections"]
    docs_connections = fetch_docs_connections_for_user(conn, user["id"])
    optimization_suggestions = queries.compute_optimization_suggestions(conn, org_id)
    # Today follows who is looking (pmo_agents.project_members): a leader's leads with portfolio
    # issues and groups single-project items one line per project; a project manager's shows only
    # their projects' items, then their next 14 days.
    # Items resting on a source this person can't read are left out (AttentionView).
    view = attention_view(request, conn, org_id, user)
    portfolio_view = None
    upcoming = None
    review_zone = org_zone(conn, org_id)
    day_sections = view.day_sections(
        zone=review_zone, project_ids=scope["project_ids"],
        leader=scope["focus"] == "portfolio" and user_is_leader(request),
        per_source=shows_per_source(scope),
    )
    portfolio_view = day_sections["portfolio"]
    attention_queue = day_sections["queue"]
    if scope["focus"] == "my_projects":
        # The org's own date, not the server's: near midnight they differ.
        upcoming = fetch_upcoming_work(conn, scope["project_ids"], datetime.now(review_zone).date())
    # Work only in Ondatrace that could affect the critical path: the team in the plan's own tool
    # can't see it. A leader sees it per project; a project manager sees their own.
    hidden_critical = []
    if portfolio_view is not None:
        hidden_critical = group_by_project(fetch_hidden_critical_work(conn, None, org_id))
    elif upcoming is not None:
        # Anything already in the next 14 days is tagged there rather than listed twice.
        listed = listed_task_ids(upcoming)
        hidden_critical = group_by_project(
            [t for t in fetch_hidden_critical_work(conn, scope["project_ids"], org_id) if t["id"] not in listed],
        )
    # Guidance in the workflow on every card Today shows (a leader's per-project groups included):
    # the people side of each next step, the viewer's own coaching tip, and outside changes.
    shown = list(attention_queue)
    if portfolio_view is not None:
        shown += [i for g in portfolio_view["project_groups"] for i in g["items"][: portfolio_view["per_project"]]]
    add_tool_updates(conn, org_id, user, shown)
    shown += [i for g in day_sections["earlier"] for i in g["items"]]
    industry_prompts = guidance.annotate(
        conn, org_id, str(user["id"]), shown,
        industry=request.state.org_membership["can_access_projects"], only_projects=view.only_projects,
    )

    # Pilot spec: a leader sees their project managers' shared takeaways straight away (never the
    # quotes), and everyone sees what others did on the items they can see (item_actions).
    from pmo_agents.portfolio_intelligence import item_actions
    from_project_managers = [
        i for i in view.queue(limit=25, project_ids=scope["project_ids"], per_source=True) if i.get("takeaway_only")
    ][:10] if user_is_leader(request) else []
    from_others = item_actions.from_others(conn, org_id, str(user["id"]), view.can_see)

    # ---- merged from notifications_view ----
    notifications = fetch_notifications(conn, org_id, status=notification_status)

    return templates.TemplateResponse(
        request, "today.html",
        {
            "org_id": org_id, "active_nav": "today", "error": error,
            "from_project_managers": from_project_managers, "from_others": from_others,
            "time_check_due": pilot_time.due(conn, org_id, str(user["id"])),
            "leader_requests": pilot_setup.leader_requests(conn, org_id) if request.state.org_membership["is_owner"] else [],
            "pilot_outcome": pilot_setup.outcome(conn, org_id),
            "focus_items": focus_items, "experienced": experienced,
            "role_suggestion": suggestion_for_role(user.get("role_category")),
            "progress": progress, "suggestions": suggestions,
            "discovery": discovery, "discovery_projects": discovery_projects,
            # Owners are asked about Jira projects added since the last import (jira_site_discovery).
            "jira_new_projects": [
                j for j in jira_import.site_connections(conn, org_id) if (j["config"] or {}).get("new_keys")
            ] if request.state.org_membership.get("is_owner") else [],
            "signal_connectors": signal_connectors,
            "connected_count": sources["connected_count"],
            "notice": notice,
            "sent_change": _sent_change(conn, org_id, sent),
            "last_scan_at": today_scan.last_scan(conn, org_id),
            **analysis_context(request, conn, org_id, str(user["id"])),
            "source_problems": sources["source_problems"],
            "slack": sources["slack"],
            "automation_enabled": automation_enabled,
            "lite_setup": (lite_setup_state(conn, org_id, str(user["id"]))
                           if request.state.plan.is_free else None),
            "setup_nudges": setup_nudges(conn, org_id, sources["connected_count"], automation_enabled, sources["jira_sites"],
                                          viewer_user_id=str(user["id"]),
                                          viewer_is_owner=bool(request.state.org_membership.get("is_owner"))),
            "calendar_connections": calendar_connections,
            "email_connections": email_connections,
            "docs_connections": docs_connections,
            "optimization_suggestions": optimization_suggestions,
            "industry_prompts": industry_prompts,
            "removed_notice": removed_item,
            "day_sections": day_sections,
            "attention_queue": attention_queue, "attention_kind_labels": ATTENTION_KIND_LABELS,
            "personal_review_dates": personal_follow_ups.active_metadata(conn, org_id, str(user["id"])),
            "notifications": notifications, "notification_status": notification_status,
            "doc_exported": doc_exported,
            "today_scope": scope, "focus_labels": FOCUS_OPTIONS,
            "portfolio_view": portfolio_view, "upcoming": upcoming, "hidden_critical": hidden_critical,
            "snoozed_items": view.snoozed_items(),
            "quiet_items": view.quiet_items(project_ids=scope["project_ids"]),
        },
    )


@router.get("/orgs/{org_id}/today/history")
def today_history_view(org_id: str, request: Request, q: str = "", status: str = "all",
                       project: str = "", start: str = "", end: str = "", page: int = 1,
                       user=Depends(require_org_access), conn=Depends(get_db)):
    from pmo_agents.portfolio_intelligence.attention_history import STATUSES
    try:
        start_day, end_day = date.fromisoformat(start) if start else None, date.fromisoformat(end) if end else None
        if project:
            from uuid import UUID
            UUID(project)
        if status not in STATUSES or not 1 <= page <= 100000 or len(q) > 200:
            raise ValueError()
        if start_day and end_day and start_day > end_day:
            raise ValueError()
    except ValueError:
        raise HTTPException(status_code=400, detail="Check the history filters.")
    zone = org_zone(conn, org_id)
    history = attention_view(request, conn, org_id, user).history(
        query=q.strip(), status=status, project_id=project or None,
        start=start_day, end=end_day, page=page, zone=zone,
    )
    from urllib.parse import urlencode
    filters = dict(q=q, status=status, project=project, start=start, end=end)
    return templates.TemplateResponse(request, "today_history.html", {
        "org_id": org_id, "active_nav": "history", "history": history, "filters": filters,
        "statuses": STATUSES, "page": page, "review_timezone": str(zone),
        "previous_url": "?" + urlencode({**filters, "page": page - 1}) if page > 1 else None,
        "next_url": "?" + urlencode({**filters, "page": page + 1}) if history["has_next"] else None,
    })


@router.get("/orgs/{org_id}/today/earlier")
def today_earlier_view(org_id: str, request: Request, before: str = "", on: str = "", page: int = 1,
                       user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        before_day = date.fromisoformat(before) if before else None
        on_day = date.fromisoformat(on) if on else None
        if not 1 <= page <= 1000:
            raise ValueError()
    except ValueError:
        raise HTTPException(status_code=400, detail="Check the earlier-day date.")
    zone = org_zone(conn, org_id)
    sections = attention_view(request, conn, org_id, user).day_sections(
        zone=zone, project_ids=request.state.today_scope["project_ids"], before=before_day, on=on_day, page=page,
    )
    return templates.TemplateResponse(request, "today_earlier.html", {
        "org_id": org_id, "active_nav": "today", "day_sections": sections,
        "attention_kind_labels": ATTENTION_KIND_LABELS, "review_timezone": str(zone),
        "on_day": on_day, "page": page,
    })


@router.post("/orgs/{org_id}/today/focus")
def set_today_focus_view(
    org_id: str, request: Request, focus: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Switch what Today leads with, for someone who has both Portfolio access and projects."""
    if focus not in request.state.today_scope["options"]:
        raise HTTPException(status_code=400, detail="That view isn't available to you.")
    set_today_focus(conn, org_id, str(user["id"]), focus)
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


def user_is_leader(request: Request) -> bool:
    """Whether Today leads with portfolio issues: the role the person stated in a pilot organization
    (pmo_agents/pilot_setup.py), otherwise an Owner or someone with Portfolio access."""
    role = (getattr(request.state, "today_scope", None) or {}).get("role")
    if role:
        return role == "leader"
    membership = request.state.org_membership
    return bool(membership["is_owner"] or membership["can_access_portfolio"])

