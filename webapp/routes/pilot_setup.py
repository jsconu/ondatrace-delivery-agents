"""A pilot organization's first-visit questions (pmo_agents/pilot_setup.py): what each person does
there, and -- for the Owner, the organization's account admin -- which sources it uses in the pilot.
require_org_access sends people here until they've answered, then they continue where they were going.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents import pilot_setup
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _next(org_id: str, next: str | None) -> str:
    """Only back into this organization's own pages, never off-site."""
    return next if next and next.startswith(f"/orgs/{org_id}/") and "//" not in next else f"/orgs/{org_id}/today"


def _may_pick_projects(request: Request) -> bool:
    """Only someone who already sees the whole portfolio may say which projects they run. For a
    member without Portfolio access, their projects are what they're allowed to see
    (resolve_today_scope's `restricted`), so the Owner assigns them on each project's page."""
    membership = request.state.org_membership
    return bool(membership["is_owner"] or membership["can_access_portfolio"])


def _continue(conn, org_id: str, user: dict, request: Request, next: str | None) -> RedirectResponse:
    step = pilot_setup.setup_step(conn, org_id, str(user["id"]), is_owner=request.state.org_membership["is_owner"])
    if step:
        return RedirectResponse(f"/orgs/{org_id}/pilot-setup?next={quote(_next(org_id, next))}", status_code=303)
    return RedirectResponse(_next(org_id, next), status_code=303)


@router.get("/orgs/{org_id}/pilot-setup")
def pilot_setup_view(org_id: str, request: Request, next: str | None = None, error: str | None = None,
                     change: str | None = None, user=Depends(require_org_access), conn=Depends(get_db)):
    is_owner = request.state.org_membership["is_owner"]
    step = pilot_setup.setup_step(conn, org_id, str(user["id"]), is_owner=is_owner)
    if step is None and change == "sources" and is_owner and pilot_setup.chosen_sources(conn, org_id) is not None:
        step, next = "sources", next or f"/orgs/{org_id}/settings"
    if step is None and change == "outcome" and is_owner and pilot_setup.chosen_sources(conn, org_id) is not None:
        step, next = "outcome", next or f"/orgs/{org_id}/settings"
    if step is None:
        return RedirectResponse(_next(org_id, next), status_code=303)
    return _page(request, conn, org_id, step, next, error)


def _page(request: Request, conn, org_id: str, step: str, next: str | None, error: str | None = None, *,
          error_field: str | None = None, outcome: dict | None = None, status_code: int = 200):
    """The setup page for one step. outcome: what was typed, when a submission is shown again."""
    projects = conn.execute(
        "SELECT id, project_name FROM projects WHERE org_id = %s AND status <> 'closed' AND project_name IS NOT NULL "
        "ORDER BY lower(project_name)", (org_id,),
    ).fetchall() if step == "role" and _may_pick_projects(request) else []
    owner_steps = ["role", "sources", "meetings", "outcome"]
    is_owner = request.state.org_membership["is_owner"]
    return templates.TemplateResponse(request, "pilot_setup.html", {
        # A field's error is shown next to that field only; any other error at the top of the page.
        "org_id": org_id, "step": step, "next": _next(org_id, next),
        "error": None if error_field else error, "field_message": error if error_field else None,
        "error_field": error_field, "setup_mode": True,
        "step_number": owner_steps.index(step) + 1 if is_owner and step in owner_steps else None,
        "step_total": len(owner_steps),
        "roles": pilot_setup.role_options(request.state.org_membership), "projects": projects,
        "sources": pilot_setup.SOURCES,
        "chosen": pilot_setup.chosen_sources(conn, org_id) or [],
        "meeting_tools": pilot_setup.MEETING_TOOLS, "chosen_meeting_tools": pilot_setup.meeting_tools(conn, org_id) or [],
        "outcome": outcome if outcome is not None else pilot_setup.outcome(conn, org_id) or {},
        "max_commitments": pilot_setup.MAX_COMMITMENTS,
        "members": conn.execute(
            "SELECT u.id, u.email FROM user_orgs uo JOIN users u ON u.id = uo.user_id WHERE uo.org_id = %s "
            "ORDER BY lower(u.email)", (org_id,)).fetchall() if step == "outcome" else [],
    }, status_code=status_code)


@router.post("/orgs/{org_id}/pilot-setup/role")
def pilot_setup_role(org_id: str, request: Request, work_role: str = Form(...), project_ids: list[str] = Form([]),
                     next: str | None = Form(None), user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        now = pilot_setup.set_work_role(conn, org_id, str(user["id"]), work_role,
                                        project_ids if _may_pick_projects(request) else [],
                                        may_lead=request.state.org_membership["is_owner"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if now != work_role and next == f"/orgs/{org_id}/settings?saved=role":
        next = f"/orgs/{org_id}/settings?saved=leader_requested"
    return _continue(conn, org_id, user, request, next)


@router.post("/orgs/{org_id}/pilot-setup/sources")
def pilot_setup_sources(org_id: str, request: Request, sources: list[str] = Form([]), next: str | None = Form(None),
                        user=Depends(require_org_access), conn=Depends(get_db)):
    if not request.state.org_membership["is_owner"]:
        raise HTTPException(status_code=403, detail="Only the organization's Owner chooses its sources.")
    try:
        pilot_setup.set_sources(conn, org_id, sources)
    except ValueError as exc:
        return _page(request, conn, org_id, "sources", next, str(exc), error_field="sources", status_code=400)
    return _continue(conn, org_id, user, request, next)


@router.post("/orgs/{org_id}/pilot-setup/outcome")
def pilot_setup_outcome(org_id: str, request: Request, outcome: str = Form(""), leader_user_id: str = Form(""),
                        commitments: str = Form(""), next: str | None = Form(None),
                        user=Depends(require_org_access), conn=Depends(get_db)):
    if not request.state.org_membership["is_owner"]:
        raise HTTPException(status_code=403, detail="Only the organization's Owner sets the pilot's outcome.")
    try:
        pilot_setup.set_outcome(conn, org_id, outcome, leader_user_id or None, commitments.splitlines())
    except pilot_setup.OutcomeError as exc:
        # Shown again with what was typed, the message next to the field it's about.
        typed = {"outcome": outcome, "leader_user_id": leader_user_id, "commitments": commitments.splitlines()}
        return _page(request, conn, org_id, "outcome", next, str(exc), error_field=exc.field, outcome=typed,
                     status_code=400)
    return _continue(conn, org_id, user, request, next)


@router.post("/orgs/{org_id}/pilot-setup/meetings")
def pilot_setup_meetings(org_id: str, request: Request, tools: list[str] = Form([]), participants_told: str = Form(""),
                         next: str | None = Form(None), user=Depends(require_org_access), conn=Depends(get_db)):
    if not request.state.org_membership["is_owner"]:
        raise HTTPException(status_code=403, detail="Only the organization's Owner chooses this.")
    try:
        pilot_setup.set_meeting_tools(conn, org_id, tools, participants_told=participants_told == "yes")
    except ValueError as exc:
        return _page(request, conn, org_id, "meetings", next, str(exc), error_field="meetings", status_code=400)
    return _continue(conn, org_id, user, request, next)

