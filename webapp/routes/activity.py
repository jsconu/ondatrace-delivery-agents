"""Read-only Orchestrator activity log for one org. orchestration_log has 15+ distinct event_type
values written by 6 different agents' tools.py files, too heterogeneous for per-type bespoke
rendering -- a deterministic one-line summary (activity_summary.summarize_event, Phase 47.5) plus
an expandable raw-detail disclosure is the right level of investment here, rather than either a
raw JSON dump as the primary view or a second LLM-narrated surface (digest/agent.py already covers
plain-English narrative, surfaced well in Notifications -- this closes a separate, narrower gap).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from pmo_agents.orchestrator_agent.activity_summary import bot_label, summarize_event
from pmo_agents.portfolio_agent.tools import get_active_projects
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/activity")
def activity_view(org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    entries = queries.fetch_orchestration_log(conn, org_id)
    project_names = {str(p["id"]): p["project_name"] for p in get_active_projects(conn, org_id)}

    for entry in entries:
        project_id = entry.get("routing_decision", {}).get("project_id")
        entry["project_name"] = project_names.get(project_id)
        entry["summary"] = summarize_event(entry["event_type"], entry.get("routing_decision"))
        entry["bot"] = bot_label(entry["event_type"], entry.get("routing_decision") or {})

    return templates.TemplateResponse(
        request, "activity.html",
        {"org_id": org_id, "active_nav": "activity", "entries": entries},
    )
