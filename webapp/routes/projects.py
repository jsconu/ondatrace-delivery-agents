"""Project list/detail views (latest Status Agent + open Risk Agent output), plus one on-demand
write action: run-scan.

Every other route here stayed deliberately read-only through Phase 10 ("no Refresh button --
nothing in the UI calls any agent's real entry point"), on the assumption that Orchestrator's
scheduled cycle (or an operator's CLI) is what keeps this data current. That assumption doesn't
hold for a validation pilot user exploring the app alone in a browser with no cron job and no
CLI access of their own -- without SOME way to trigger a scan, Risk/Status data never appears no
matter what they add to Schedule, which reads as "nothing works" rather than "nothing's been
scanned yet." run-scan is a narrow, explicit exception to the read-only convention for exactly
that reason, not a reversal of it -- Backlog/BA grooming and the Digest/Retrospective agents stay
CLI-only.
"""

from __future__ import annotations

from pmo_agents.llm_usage import AIUsageLimitError, ai_error_message

from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse

from pmo_agents import agent_config
from pmo_agents import jira_import
from pmo_agents.analytics.tools import record_pilot_event
from pmo_agents.backlog_ba.change_control import fetch_pending_milestone_changes
from pmo_agents.backlog_ba.tools import close_project, fetch_unaccepted_epics
from pmo_agents.budget.tools import fetch_actual_spend, fetch_actual_spend_batch, fetch_budget_amounts_batch
from pmo_agents.docs_export.base import DocsClient
from pmo_agents.docs_export.sections import build_project_status_doc_sections, build_retrospective_doc_sections
from pmo_agents.docs_export.tools import export_document, fetch_connections_for_user as fetch_docs_connections_for_user
from pmo_agents.entitlements import EntitlementError
from pmo_agents.operating_mode import set_operating_mode
from pmo_agents.orchestrator_agent.agent import get_status_on_demand
from pmo_agents.project_members import ROLES as PROJECT_ROLES
from pmo_agents.project_members import list_project_members as fetch_project_people
from pmo_agents.project_members import remove_project_member, set_project_member
from pmo_agents.schedule.plan_home import plan_home_options, resolve_plan_home, set_plan_home
from pmo_agents.plan import plan_for
from pmo_agents.project_evidence import fetch_unextracted_evidence, propose_from_project_evidence
from pmo_agents.portfolio_agent.tools import (
    fetch_latest_status_batch,
    fetch_open_risks_batch,
    get_active_projects,
)
from pmo_agents.retrospective_agent.tools import fetch_latest_retrospective
from pmo_agents.resource_audit import record_export
from pmo_agents.risk_agent.agent import run_risk_scan
from pmo_agents.risk_agent.tools import (
    MITIGATION_STATUSES, fetch_open_issues, mark_issue_wont_fix, resolve_issue,
    set_issue_mitigation, set_risk_mitigation,
)
from pmo_agents.status_agent.agent import run_status_check
from pmo_agents.status_agent.tools import fetch_prior_status
from pmo_agents.source_access import can_read_evidence_refs
from pmo_agents.task_update_agent.tools import fetch_pending_task_updates
from pmo_agents.portfolio_intelligence.attention import (
    ATTENTION_KIND_LABELS,
)
from webapp import queries
from webapp.auth import require_org_access, require_org_owner
from webapp.deps import get_db, get_google_docs_client, get_llm_client, get_pdf_renderer, get_word_docs_client
from webapp.org_access import attention_view
from webapp.schedule_view import build_schedule_view
from webapp.templating import templates
from webapp.work_overview import HEALTH_LABELS, project_snapshots

router = APIRouter()


@router.get("/orgs/{org_id}/projects")
def list_projects_view(
    org_id: str, request: Request, group: str | None = None, error: str | None = None, message: str | None = None,
    q: str = Query("", max_length=120), health: str = "",
    user=Depends(require_org_access), conn=Depends(get_db),
):
    projects = get_active_projects(conn, org_id)
    project_ids = [str(p["id"]) for p in projects]
    status_batch = fetch_latest_status_batch(conn, project_ids)
    budget_batch = fetch_budget_amounts_batch(conn, project_ids)
    rate_config = agent_config.get_config(conn, "budget", "rate_thresholds", org_id) or {}
    hourly_rate = rate_config.get("default_hourly_rate", 100)
    spend_batch = fetch_actual_spend_batch(conn, project_ids, hourly_rate)
    groups_batch = queries.fetch_project_groups_batch(conn, project_ids)
    all_groups = queries.fetch_project_groups(conn, org_id)
    attention_batch = attention_view(request, conn, org_id, user).summary_by_project()
    snapshots = project_snapshots(conn, org_id, project_ids)
    health = health if health in HEALTH_LABELS else ""
    q = q.strip()

    # An unrecognized/stale ?group= (e.g. the group was just deleted by someone else while this
    # tab still had the filtered URL open) falls back to showing everything rather than an empty,
    # confusing list -- checked ONCE against the org's real group list here, not per-project below,
    # since a deleted group id would otherwise never match ANY project's groups and silently filter
    # every row out instead of falling back (a real bug this exact comment used to just assert away).
    if group and group not in {g["id"] for g in all_groups}:
        group = None

    rows = []
    for p in projects:
        pid = str(p["id"])
        project_groups = groups_batch.get(pid, [])
        if group and group not in {g["id"] for g in project_groups}:
            continue
        facts = snapshots[pid]
        if q and q.casefold() not in (p["project_name"] + " " + " ".join(facts["leads"])).casefold():
            continue
        if health and facts["bucket"] != health:
            continue
        completion = facts
        budget_amount = budget_batch.get(pid)
        spend = spend_batch.get(pid, {}).get("total_spend", 0)
        if budget_amount is None:
            budget_status = "no_target"
        elif spend > budget_amount:
            budget_status = "over_budget"
        else:
            budget_status = "under_budget"
        applied_group_ids = {g["id"] for g in project_groups}
        rows.append({
            "id": pid, "project_name": p["project_name"], "status_row": status_batch.get(pid),
            "completion": completion, "budget_status": budget_status, "groups": project_groups,
            "attention": attention_batch.get(pid),
            "facts": facts,
            "can_report": not request.state.today_scope["restricted"]
                          or pid in request.state.today_scope["my_project_ids"],
            "ungrouped": [g for g in all_groups if g["id"] not in applied_group_ids],
        })
    plan = request.state.plan
    free_project_slots, free_active, free_cap = None, 0, 0
    project_offer = None
    if plan.is_free and not plan.is_solo:
        from pmo_agents.billing.upgrade_offer import offer_for, PROJECTS
        project_offer = offer_for(conn, org_id, PROJECTS, is_owner=bool(request.state.org_membership["is_owner"]))
    if plan.is_free:
        active = conn.execute("SELECT count(*) AS n FROM projects WHERE org_id = %s AND status <> 'closed'",
                              (org_id,)).fetchone()["n"]
        free_project_slots = max(0, plan.limits.max_active_projects - active)
        free_active, free_cap = active, plan.limits.max_active_projects
    return templates.TemplateResponse(
        request, "projects_list.html",
        {
            "org_id": org_id, "active_nav": "projects", "projects": rows, "free_project_slots": free_project_slots,
            "project_offer": project_offer, "free_active": free_active, "free_cap": free_cap,
            "all_groups": all_groups, "selected_group": group, "error": error, "message": message,
            "jira_sites": jira_import.site_connections(conn, org_id),
            "q": q, "health": health, "health_options": HEALTH_LABELS, "total_projects": len(projects),
        },
    )


@router.post("/orgs/{org_id}/projects/groups")
def create_project_group_view(
    org_id: str, name: str = Form(...), user=Depends(require_org_access), conn=Depends(get_db),
):
    result = queries.create_project_group(conn, org_id, name)
    url = f"/orgs/{org_id}/projects"
    if not result["created"]:
        url += f"?error={quote(result['error'])}"
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/groups/{group_id}/delete")
def delete_project_group_view(
    org_id: str, group_id: str, user=Depends(require_org_access), conn=Depends(get_db),
):
    queries.delete_project_group(conn, org_id, group_id)
    return RedirectResponse(url=f"/orgs/{org_id}/projects", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/groups/add")
def add_project_to_group_view(
    org_id: str, project_id: str, group_id: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    result = queries.add_project_to_group(conn, org_id, project_id, group_id)
    url = f"/orgs/{org_id}/projects"
    if not result["added"]:
        url += f"?error={quote(result['error'])}"
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/groups/{group_id}/remove")
def remove_project_from_group_view(
    org_id: str, project_id: str, group_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    queries.remove_project_from_group(conn, org_id, project_id, group_id)
    return RedirectResponse(url=f"/orgs/{org_id}/projects", status_code=303)


def _visible_project_risks_and_issues(
    conn, org_id: str, project_id: str, viewer_user_id: str,
) -> tuple[list[dict], list[dict]]:
    """Project risks/issues visible to this viewer under their source-evidence audience."""
    risks = [
        row for row in fetch_open_risks_batch(conn, [project_id]).get(project_id, [])
        if can_read_evidence_refs(conn, org_id, viewer_user_id, row.get("evidence"))
    ]
    issues = [
        row for row in fetch_open_issues(conn, project_id)
        if can_read_evidence_refs(conn, org_id, viewer_user_id, row.get("evidence"))
    ]
    return risks, issues


@router.get("/orgs/{org_id}/projects/{project_id}")
def project_detail_view(
    org_id: str, project_id: str, request: Request, error: str | None = None, doc_exported: str | None = None,
    proposals: str | None = None, detail: str = "high", view: str = "gantt",
    opened: str | None = Query(None, alias="open"), closed: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    # The project page leads with the whole schedule at High level; its toggles come back here.
    schedule = build_schedule_view(
        conn, org_id, project_id, str(user["id"]), base_path=f"/orgs/{org_id}/projects/{project_id}",
        detail=detail, view=view, opened=opened, closed=closed, anchor="#schedule",
    )

    status = fetch_prior_status(conn, project_id)
    viewer_id = str(user["id"])
    open_risks, open_issues = _visible_project_risks_and_issues(
        conn, org_id, project_id, viewer_id
    )
    unaccepted_epics = (
        fetch_unaccepted_epics(conn, project_id) if project["status"] == "finalized" else []
    )
    pending_task_update_count = len(fetch_pending_task_updates(conn, project_id))
    pending_milestone_change_count = len(fetch_pending_milestone_changes(conn, project_id))
    retrospective = (
        fetch_latest_retrospective(conn, project_id) if project["status"] == "closed" else None
    )
    docs_connections = fetch_docs_connections_for_user(conn, user["id"])
    discovery_evidence = [
        dict(row)
        for row in conn.execute(
            """
            SELECT im.id AS inbox_message_id, im.source, im.author, im.body, im.occurred_at,
                   im.source_url, pel.confidence
            FROM project_evidence_links pel
            JOIN inbox_messages im ON im.id = pel.inbox_message_id
            WHERE pel.project_id = %s AND pel.link_type = 'discovery'
            ORDER BY COALESCE(im.occurred_at, im.created_at)
            """,
            (project_id,),
        ).fetchall()
        if can_read_evidence_refs(
            conn, org_id, viewer_id, [{"message_id": str(row["inbox_message_id"])}]
        )
    ]

    completion = queries.compute_project_completion(conn, project_id)
    rate_config = agent_config.get_config(conn, "budget", "rate_thresholds", org_id) or {}
    hourly_rate = rate_config.get("default_hourly_rate", 100)
    spend = fetch_actual_spend(conn, project_id, hourly_rate)
    return templates.TemplateResponse(
        request, "project_detail.html",
        {
            "org_id": org_id, "active_nav": "projects", "project": project, "evidence_proposals": proposals,
            "claude_saved": _claude_saved(conn, org_id, str(user["id"]), project_id),
            "unread_evidence_count": len(fetch_unextracted_evidence(
                conn, project_id, org_id=org_id, viewer_user_id=str(user["id"])
            )),
            "status": status, "open_risks": open_risks, "open_issues": open_issues,
            "snapshot": project_snapshots(conn, org_id, [project_id])[project_id],
            "can_report": not request.state.today_scope["restricted"]
                          or project_id in request.state.today_scope["my_project_ids"],
            "mitigation_statuses": MITIGATION_STATUSES,
            "unaccepted_epics": unaccepted_epics, "pending_task_update_count": pending_task_update_count,
            "pending_milestone_change_count": pending_milestone_change_count,
            "retrospective": retrospective, "completion": completion, "spend": spend,
            "error": error, "docs_connections": docs_connections, "doc_exported": doc_exported,
            "discovery_evidence": discovery_evidence, "schedule": schedule,
            "project_attention": attention_view(request, conn, org_id, user).queue(limit=500, project_ids=[project_id], per_source=True),
            "project_people": fetch_project_people(conn, project_id),
            "plan_home": resolve_plan_home(conn, project_id),
            "plan_home_options": plan_home_options(conn, project_id),
            "can_set_plan_home": _can_manage_project(request, conn, project_id, str(user["id"])),
            "org_members": (
                queries.list_org_members(conn, org_id) if request.state.org_membership["is_owner"] else []
            ),
            "member_roles": PROJECT_ROLES,
            "attention_kind_labels": ATTENTION_KIND_LABELS,
            "related_projects": [
                dict(r) for r in conn.execute(
                    "SELECT pr.*, p.project_name AS target_project_name "
                    "FROM project_relationships pr JOIN projects p ON p.id = pr.target_project_id "
                    "WHERE pr.org_id = %s AND pr.source_project_id = %s AND pr.active "
                    "ORDER BY p.project_name",
                    (org_id, project_id),
                ).fetchall()
            ],
            "relationship_targets": [
                dict(r) for r in conn.execute(
                    "SELECT id, project_name FROM projects "
                    "WHERE org_id = %s AND id <> %s AND status = 'finalized' ORDER BY project_name",
                    (org_id, project_id),
                ).fetchall()
            ],
        },
    )


@router.get("/orgs/{org_id}/projects/{project_id}/export.pdf")
def project_export_pdf(
    org_id: str, project_id: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db),
    pdf_renderer=Depends(get_pdf_renderer),
):
    """Render a plain stakeholder-safe PDF from the same status/risk/issue data as the project page."""
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    status = fetch_prior_status(conn, project_id)
    open_risks, open_issues = _visible_project_risks_and_issues(
        conn, org_id, project_id, str(user["id"])
    )
    html = templates.get_template("project_status_pdf.html").render(
        {
            "title": f"{project['project_name']} — Status Report", "generated_at": datetime.now(timezone.utc),
            "status": status, "open_risks": open_risks, "open_issues": open_issues,
            "themed": False, "theme_display": None, "theme_quote": None, "theme_icon_data_uri": None,
        }
    )
    pdf_bytes = pdf_renderer.render(html)
    record_export(
        conn, org_id=org_id, actor_user_id=str(user["id"]),
        object_type="project", object_id=project_id,
        action="export_pdf", destination="browser",
    )
    return Response(
        content=pdf_bytes, media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="project-status.pdf"'},
    )


def _docs_client_for(connection: dict, google_docs_client: DocsClient, word_docs_client: DocsClient) -> DocsClient:
    return google_docs_client if connection["provider"] == "google" else word_docs_client


@router.post("/orgs/{org_id}/projects/{project_id}/export-doc/{connection_id}")
def project_export_doc_view(
    org_id: str, project_id: str, connection_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
    google_docs_client: DocsClient = Depends(get_google_docs_client),
    word_docs_client: DocsClient = Depends(get_word_docs_client),
):
    """Reuses the exact same status/open_risks/open_issues context project_export_pdf already
    fetches, exported into a real, editable Google Doc / Word doc via the current user's own
    connected docs account."""
    url = f"/orgs/{org_id}/projects/{project_id}"
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    connection = next(
        (c for c in fetch_docs_connections_for_user(conn, user["id"]) if str(c["id"]) == connection_id), None,
    )
    if connection is None:
        return RedirectResponse(url=f"{url}?error={quote('No such connected docs account.')}", status_code=303)

    status = fetch_prior_status(conn, project_id)
    open_risks, open_issues = _visible_project_risks_and_issues(
        conn, org_id, project_id, str(user["id"])
    )
    sections = build_project_status_doc_sections(project["project_name"], status, open_risks, open_issues)

    docs_client = _docs_client_for(connection, google_docs_client, word_docs_client)
    try:
        result = export_document(
            conn, user["id"], connection_id, docs_client, "project_status", project_id,
            f"{project['project_name']} — Status Report", sections,
        )
    except Exception as exc:
        return RedirectResponse(
            url=f"{url}?error={quote('Could not export to a document. Reconnect the docs account or try again.')}",
            status_code=303,
        )
    record_export(
        conn, org_id=org_id, actor_user_id=str(user["id"]),
        object_type="project", object_id=project_id,
        action="export_document", destination=connection["provider"],
    )
    return RedirectResponse(url=f"{url}?doc_exported={quote(result['external_url'] or '')}", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/retrospective/export-doc/{connection_id}")
def retrospective_export_doc_view(
    org_id: str, project_id: str, connection_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
    google_docs_client: DocsClient = Depends(get_google_docs_client),
    word_docs_client: DocsClient = Depends(get_word_docs_client),
):
    url = f"/orgs/{org_id}/projects/{project_id}"
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    retrospective = fetch_latest_retrospective(conn, project_id)
    if retrospective is None:
        raise HTTPException(status_code=404, detail="no retrospective has been generated for this project yet")

    connection = next(
        (c for c in fetch_docs_connections_for_user(conn, user["id"]) if str(c["id"]) == connection_id), None,
    )
    if connection is None:
        return RedirectResponse(url=f"{url}?error={quote('No such connected docs account.')}", status_code=303)

    sections = build_retrospective_doc_sections(retrospective)
    docs_client = _docs_client_for(connection, google_docs_client, word_docs_client)
    try:
        result = export_document(
            conn, user["id"], connection_id, docs_client, "retrospective", project_id,
            f"{project['project_name']} — Retrospective", sections,
        )
    except Exception as exc:
        return RedirectResponse(
            url=f"{url}?error={quote('Could not export to a document. Reconnect the docs account or try again.')}",
            status_code=303,
        )
    record_export(
        conn, org_id=org_id, actor_user_id=str(user["id"]),
        object_type="retrospective", object_id=project_id,
        action="export_document", destination=connection["provider"],
    )
    return RedirectResponse(url=f"{url}?doc_exported={quote(result['external_url'] or '')}", status_code=303)


def _claude_saved(conn, org_id: str, user_id: str, project_id: str) -> list[dict]:
    """Show the signed-in person's own saved updates on this project, newest first."""
    from pmo_agents import host_evidence_store
    return host_evidence_store.list_private(conn, org_id, user_id, project_id, limit=25).get("items", [])


@router.post("/orgs/{org_id}/projects/{project_id}/claude-saved/{evidence_id}/delete")
def delete_claude_saved(org_id: str, project_id: str, evidence_id: str,
                        user=Depends(require_org_access), conn=Depends(get_db)):
    from pmo_agents import host_evidence_store
    host_evidence_store.delete_private(conn, org_id, str(user["id"]), evidence_id)
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}#claude-saved", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/run-scan")
def run_scan_view(
    org_id: str, project_id: str, user=Depends(require_org_access), conn=Depends(get_db),
    llm_client=Depends(get_llm_client),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    url = f"/orgs/{org_id}/projects/{project_id}"
    try:
        run_status_check(conn, org_id, project_id, llm_client=llm_client)
        run_risk_scan(conn, org_id, project_id, llm_client=llm_client)
    except EntitlementError as exc:
        return RedirectResponse(url=f"{url}?error={quote(str(exc))}", status_code=303)
    except Exception as exc:
        return RedirectResponse(
            url=f"{url}?error={quote(ai_error_message(exc, 'The scan could not complete (the assistant may be temporarily unavailable). Please try again.'))}",
            status_code=303,
        )
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/generate-update")
def generate_update_view(
    org_id: str, project_id: str, user=Depends(require_org_access), conn=Depends(get_db),
    llm_client=Depends(get_llm_client),
):
    """Reuses orchestrator_agent.agent.get_status_on_demand directly (Status -> an internal_team
    Comms draft) -- pure wiring onto an already-tested, already-entitlement-gated entry point.
    get_status_on_demand routes through dispatch_specialist internally, which CATCHES
    EntitlementError into a "skipped_not_entitled" outcome rather than raising it, so the
    not-entitled case is read off the returned dict, not a caught exception."""
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    url = f"/orgs/{org_id}/projects/{project_id}"
    try:
        result = get_status_on_demand(conn, org_id, project_id, llm_client=llm_client)
    except Exception as exc:
        return RedirectResponse(
            url=f"{url}?error={quote(ai_error_message(exc, 'Could not generate an update right now (the assistant may be temporarily unavailable). Please try again.'))}",
            status_code=303,
        )

    status_outcome = result["status"]["outcome"]
    if status_outcome == "skipped_not_entitled":
        return RedirectResponse(url=f"{url}?error={quote(result['status']['detail'])}", status_code=303)
    if status_outcome != "dispatched":
        return RedirectResponse(
            url=f"{url}?error={quote(result['status']['detail'] if status_outcome == 'skipped_ai_limit' else 'Could not generate an update right now.')}", status_code=303,
        )
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/reports", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/close")
def close_project_view(
    org_id: str, project_id: str, user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = close_project(conn, org_id, project_id)
    url = f"/orgs/{org_id}/projects/{project_id}"
    if not result["closed"]:
        if "unaccepted_epics" in result:
            names = ", ".join(e["title"] for e in result["unaccepted_epics"])
            message = f"Cannot close: {len(result['unaccepted_epics'])} deliverable(s) still need acceptance: {names}"
        else:
            message = result.get("error", "This project could not be closed.")
        url += f"?error={quote(message)}"
    else:
        url += "?closed=1"
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/operating-mode")
def set_operating_mode_view(
    org_id: str, project_id: str, operating_mode: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = set_operating_mode(conn, project_id, operating_mode)
    url = f"/orgs/{org_id}/projects/{project_id}"
    if not result["updated"]:
        url += f"?error={quote(result.get('error', 'Could not update operating mode.'))}"
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/risks/{risk_id}/mitigation")
def update_risk_mitigation_view(
    org_id: str, project_id: str, risk_id: str,
    mitigation_owner: str = Form(""), mitigation_plan: str = Form(""),
    mitigation_status: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    if queries.fetch_project(conn, org_id, project_id) is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        result = set_risk_mitigation(
            conn, project_id, risk_id, owner=mitigation_owner, plan=mitigation_plan,
            status=mitigation_status, changed_by=user["email"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not result["updated"]:
        raise HTTPException(status_code=404, detail="risk not found")
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}#risks", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/issues/{issue_id}/mitigation")
def update_issue_mitigation_view(
    org_id: str, project_id: str, issue_id: str,
    mitigation_owner: str = Form(""), mitigation_plan: str = Form(""),
    mitigation_status: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    if queries.fetch_project(conn, org_id, project_id) is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        result = set_issue_mitigation(
            conn, project_id, issue_id, owner=mitigation_owner, plan=mitigation_plan,
            status=mitigation_status, changed_by=user["email"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not result["updated"]:
        raise HTTPException(status_code=404, detail="issue not found")
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}#issues", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/issues/{issue_id}/resolve")
def resolve_issue_view(
    org_id: str, project_id: str, issue_id: str, resolved_by: str = Form(...),
    resolution_notes: str | None = Form(None), user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = resolve_issue(conn, project_id, issue_id, resolved_by, resolution_notes)
    url = f"/orgs/{org_id}/projects/{project_id}"
    if not result["resolved"]:
        url += f"?error={quote('That issue could not be resolved (not found for this project).')}"
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/issues/{issue_id}/wont-fix")
def wont_fix_issue_view(
    org_id: str, project_id: str, issue_id: str, resolved_by: str = Form(...),
    resolution_notes: str | None = Form(None), user=Depends(require_org_access), conn=Depends(get_db),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")

    result = mark_issue_wont_fix(conn, project_id, issue_id, resolved_by, resolution_notes)
    url = f"/orgs/{org_id}/projects/{project_id}"
    if not result["marked_wont_fix"]:
        url += f"?error={quote('That issue could not be marked wont-fix (not found for this project).')}"
    return RedirectResponse(url=url, status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/relationships")
def create_project_relationship_view(
    org_id: str,
    project_id: str,
    target_project_id: str = Form(...),
    relationship_type: str = Form(...),
    description: str | None = Form(None),
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    if relationship_type not in {"dependency", "shared_resource", "shared_commitment", "sequence", "other"}:
        raise HTTPException(status_code=400, detail="invalid relationship type")
    source = queries.fetch_project(conn, org_id, project_id)
    target = queries.fetch_project(conn, org_id, target_project_id)
    if source is None or target is None or project_id == target_project_id:
        raise HTTPException(status_code=400, detail="invalid project relationship")
    conn.execute(
        """
        INSERT INTO project_relationships (
          org_id, source_project_id, target_project_id, relationship_type, description, confidence
        )
        VALUES (%s, %s, %s, %s, %s, 1.0)
        """,
        (org_id, project_id, target_project_id, relationship_type, description),
    )
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/relationships/{relationship_id}/remove")
def remove_project_relationship_view(
    org_id: str,
    project_id: str,
    relationship_id: str,
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    conn.execute(
        "UPDATE project_relationships SET active = false, updated_at = now() "
        "WHERE id = %s AND org_id = %s AND source_project_id = %s",
        (relationship_id, org_id, project_id),
    )
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/confirm-discovery")
def confirm_discovered_project_view(
    org_id: str,
    project_id: str,
    project_name: str = Form(...),
    sponsor: str = Form(""),
    target_completion_date: str = Form(""),
    problem_statement: str = Form(""),
    user=Depends(require_org_access),
    conn=Depends(get_db),
    llm_client=Depends(get_llm_client),
):
    """Correct the small amount of inferred structure and start monitoring.

    Discovery-created projects do not need a complete charter before they become useful. Explicit
    human confirmation promotes the reconstructed fields to verified state and finalizes the
    project; missing optional fields stay empty rather than forcing data entry.
    """
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    if project["status"] != "draft":
        raise HTTPException(status_code=400, detail="project is already active")

    name = project_name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="project name is required")

    confidence = dict(project.get("intake_confidence") or {})
    confidence["project_name"] = "confirmed"
    confidence["sponsor"] = "confirmed" if sponsor.strip() else "unconfirmed"
    confidence["target_completion_date"] = (
        "confirmed" if target_completion_date.strip() else "unconfirmed"
    )
    confidence["problem_statement"] = (
        "confirmed" if problem_statement.strip() else "unconfirmed"
    )

    conn.execute(
        """
        UPDATE projects
        SET project_name = %s,
            sponsor = NULLIF(%s, ''),
            target_completion_date = NULLIF(%s, ''),
            problem_statement = NULLIF(%s, ''),
            intake_confidence = %s::jsonb,
            status = 'finalized',
            finalized_at = now()
        WHERE id = %s AND org_id = %s
        """,
        (
            name,
            sponsor.strip(),
            target_completion_date.strip(),
            problem_statement.strip(),
            __import__("json").dumps(confidence),
            project_id,
            org_id,
        ),
    )
    record_pilot_event(
        conn, org_id=org_id, user_id=str(user["id"]),
        event_name="discovered_project_confirmed",
        entity_type="project", entity_id=project_id,
        metadata={"project_name": name},
    )
    # A freshly reconstructed project has no tasks, so no detector can find anything yet; read the
    # signals it was built from for the risks, issues and tasks they already establish. Never
    # blocks confirming -- the project is monitored either way and the signals stay unread for later.
    try:
        found = propose_from_project_evidence(
            conn, org_id, project_id, llm_client=llm_client, viewer_user_id=str(user["id"])
        )
        evidence_param = f"&proposals={found['proposals']}"
    except AIUsageLimitError as exc:
        evidence_param = "&error=" + quote(str(exc))
    except Exception:  # noqa: BLE001 -- an LLM outage or missing entitlement must not undo the confirm
        evidence_param = "&proposals=failed"
    return RedirectResponse(
        url=f"/orgs/{org_id}/projects/{project_id}?confirmed=1{evidence_param}",
        status_code=303,
    )


@router.post("/orgs/{org_id}/projects/{project_id}/evidence/read")
def read_project_evidence_view(
    org_id: str, project_id: str, user=Depends(require_org_access), conn=Depends(get_db),
    llm_client=Depends(get_llm_client),
):
    """Read the project's not-yet-read source signals for risks, issues and tasks (project_evidence).
    A deliberate button, never a page view: it costs an LLM call."""
    if queries.fetch_project(conn, org_id, project_id) is None:
        raise HTTPException(status_code=404, detail="project not found")
    try:
        found = propose_from_project_evidence(
            conn, org_id, project_id, llm_client=llm_client, viewer_user_id=str(user["id"])
        )
    except EntitlementError:
        message = quote("Reading source signals isn't enabled for this organization.")
        return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}?error={message}", status_code=303)
    except AIUsageLimitError as exc:
        return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}?error={quote(str(exc))}", status_code=303)
    except Exception:  # noqa: BLE001 -- surface a readable retry message, not a 500
        return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}?proposals=failed", status_code=303)
    return RedirectResponse(
        url=f"/orgs/{org_id}/projects/{project_id}?proposals={found['proposals']}", status_code=303,
    )


@router.post("/orgs/{org_id}/projects/{project_id}/people")
def add_project_person_view(
    org_id: str, project_id: str, user_id: str = Form(...), role: str = Form("member"),
    user=Depends(require_org_owner), conn=Depends(get_db),
):
    """An Owner puts someone on this project, or changes their role. A manager's Today then shows
    this project's items and schedule."""
    try:
        set_project_member(conn, org_id, project_id, user_id, role, added_by=user["email"])
    except ValueError as exc:
        return RedirectResponse(
            url=f"/orgs/{org_id}/projects/{project_id}?error={quote(str(exc))}#people", status_code=303,
        )
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}#people", status_code=303)


@router.post("/orgs/{org_id}/projects/{project_id}/people/{user_id}/remove")
def remove_project_person_view(
    org_id: str, project_id: str, user_id: str, user=Depends(require_org_owner), conn=Depends(get_db),
):
    if queries.fetch_project(conn, org_id, project_id) is None:
        raise HTTPException(status_code=404, detail="project not found")
    remove_project_member(conn, project_id, user_id)
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}#people", status_code=303)


def _can_manage_project(request: Request, conn, project_id: str, user_id: str) -> bool:
    """An Owner, or this project's manager."""
    if request.state.org_membership["is_owner"]:
        return True
    return conn.execute(
        "SELECT 1 FROM project_members WHERE project_id = %s AND user_id = %s AND role = 'manager'",
        (project_id, user_id),
    ).fetchone() is not None


@router.post("/orgs/{org_id}/projects/{project_id}/plan-home")
def set_plan_home_view(
    org_id: str, project_id: str, request: Request, plan_home: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Say where this project's plan lives: Ondatrace, a connected planning tool, or its plan file."""
    if queries.fetch_project(conn, org_id, project_id) is None:
        raise HTTPException(status_code=404, detail="project not found")
    if not _can_manage_project(request, conn, project_id, str(user["id"])):
        raise HTTPException(status_code=403, detail="Only an Owner or this project's manager can change this.")
    try:
        set_plan_home(conn, project_id, plan_home)
    except ValueError as exc:
        return RedirectResponse(
            url=f"/orgs/{org_id}/projects/{project_id}?error={quote(str(exc))}#plan-home", status_code=303,
        )
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}#plan-home", status_code=303)

