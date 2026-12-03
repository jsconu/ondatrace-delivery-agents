"""Pilot usage (pmo_agents/pilot_usage.py, docs/pilot-spec.md "Usage"): the leader and the Owner see
everyone's counts and dates; anyone else sees only their own. No content, no ranking."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from pmo_agents import pilot_setup, pilot_usage
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/usage")
def usage_view(org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    me = str(user["id"])
    everyone = pilot_usage.can_see_everyone(request.state.org_membership, pilot_setup.work_role(conn, org_id, me))
    return templates.TemplateResponse(request, "pilot_usage.html", {
        "org_id": org_id, "active_nav": "settings", "everyone": everyone,
        "people": pilot_usage.people(conn, org_id, only_user_id=None if everyone else me),
        "org_tools": pilot_usage.org_tools(conn, org_id),
    })
