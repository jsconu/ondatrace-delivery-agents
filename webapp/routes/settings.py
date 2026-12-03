"""Settings, one of the five destinations (docs/implementation/pilot-scope.md): your own role here,
and for Owners and admins the organization's members, analysis schedule, agent memory and pilot
sources -- one page that links to the existing ones rather than replacing them."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents import leader_sharing, mcp_auth, pilot_setup
from pmo_agents.billing import design_partner
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/settings")
def settings_view(org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    sources = pilot_setup.chosen_sources(conn, org_id)
    return templates.TemplateResponse(request, "settings.html", {
        "org_id": org_id, "active_nav": "settings",
        # The Claude (or other assistant) this person connected to this organization, for the status line.
        "claude_connections": [g for g in mcp_auth.list_grants(conn, str(user["id"])) if g["org_id"] == org_id],
        "role": pilot_setup.work_role(conn, org_id, str(user["id"])), "roles": pilot_setup.role_options(request.state.org_membership),
        "pilot_sources": [pilot_setup.SOURCES[k].label for k in sources] if sources is not None else None,
        "outcome": pilot_setup.outcome(conn, org_id),
        "sharing": {kind: leader_sharing.preference(conn, org_id, str(user["id"]), kind) for kind in leader_sharing.KINDS},
        "saved": request.query_params.get("saved"),
        "design_partner_term": design_partner.term(conn, org_id),
        "leader_requested": pilot_setup.leader_requested(conn, org_id, str(user["id"])),
    })


@router.post("/orgs/{org_id}/settings/sharing")
def save_sharing(org_id: str, email: str = Form(...), meetings: str = Form(...),
                 user=Depends(require_org_access), conn=Depends(get_db)):
    """A person's choice for their own email and meetings: share project takeaways with leaders
    automatically when project team members are involved, or ask first (leader_sharing)."""
    try:
        leader_sharing.set_preference(conn, org_id, str(user["id"]), "email", email)
        leader_sharing.set_preference(conn, org_id, str(user["id"]), "meetings", meetings)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(f"/orgs/{org_id}/settings?saved={quote('sharing')}#sharing", status_code=303)
