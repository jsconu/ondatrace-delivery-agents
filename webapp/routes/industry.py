"""Industry watch pages: what's changing outside the organization that affects its projects.

Every member can read the items (they're about public news, scoped to this org's projects). Only an
Owner can change the watch profile, turn it on, or run a check -- each run searches the web on the
org's behalf and is billed. "Check now" only asks for a check; the background worker runs it (it takes
a minute or two, too long for a web request) and the page shows how it went.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents import llm_usage
from pmo_agents.industry_watch import tools
from pmo_agents.industry_watch.brief import Brief
from webapp.auth import require_org_access, require_org_owner
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()

# Each check searches the web and is billed, so a manual check waits this long after the last one.
RUN_COOLDOWN_MINUTES = 15
# A requested check the worker hasn't picked up after this long is worth saying so on the page.
SLOW_CHECK_MINUTES = 10
# How long the result of a requested check stays at the top of the page after it finishes.
FRESH_RESULT_MINUTES = 30

_SKIPPED = {"industry_watch_disabled": "Industry watch was off, so nothing was checked.",
            "no_active_projects": "There were no active projects to check against.",
            "llm_cap": "Your organization's AI use for today is used up, so the check will run tomorrow.",
            "budget": "Your organization has reached its monthly AI budget, so the check didn't run."}


def _last_check_message(last: dict | None) -> tuple[str, bool] | None:
    """How the most recent requested check ended, as (message, is_problem)."""
    if not last:
        return None
    if last["status"] != "succeeded":
        return "The last check didn't finish. Try again in a little while.", True
    result = last["result"] or {}
    if result.get("skipped"):
        return _SKIPPED.get(result["skipped"], "Nothing was checked."), False
    found = int(result.get("items") or 0)
    if found:
        return f"Found {found} new item{'s' if found != 1 else ''} that affect your projects.", False
    return "Nothing new affects your projects right now.", False


@router.get("/orgs/{org_id}/industry")
def industry_view(
    request: Request, org_id: str, notice: str | None = None, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    brief = Brief(conn, org_id)
    section = request.query_params.get("section")
    shown = brief.stories(section)
    check = tools.check_state(conn, org_id)
    now = datetime.now(timezone.utc)
    requested_at, last = check["requested_at"], check["last"]
    return templates.TemplateResponse(request, "industry.html", {
        "check_requested_at": requested_at,
        "check_is_slow": bool(requested_at and now - requested_at > timedelta(minutes=SLOW_CHECK_MINUTES)),
        "last_check": last, "last_check_message": _last_check_message(last),
        "last_check_is_fresh": bool(last and now - last["finished_at"] < timedelta(minutes=FRESH_RESULT_MINUTES)),
        "check_cost": llm_usage.job_cost(conn, org_id, ["industry_watch", tools.REQUESTED_CHECK_JOB]),
        "org_id": org_id, "active_nav": "industry", "notice": notice, "error": error,
        "profile": brief.profile, "lead": shown[0] if shown else None, "rest": shown[1:], "count": len(brief.items),
        "kinds": brief.sections(), "section": section, "kind_labels": tools.KIND_LABELS,
        "projects": tools.active_projects(conn, org_id),
        "suggestions": brief.suggestions(), "weights": brief.weights,
    })


@router.post("/orgs/{org_id}/industry/weights")
async def save_industry_weights(request: Request, org_id: str, user=Depends(require_org_owner), conn=Depends(get_db)):
    form = await request.form()
    tools.save_weights(conn, org_id, {k: str(form.get(f"w_{k}") or "normal") for k in tools.KINDS})
    return RedirectResponse(f"/orgs/{org_id}/industry?notice={quote('Saved.')}#tune", status_code=303)


@router.post("/orgs/{org_id}/industry/suggestions")
def add_industry_suggestion(
    org_id: str, field: str = Form(...), value: str = Form(...),
    user=Depends(require_org_owner), conn=Depends(get_db),
):
    if field not in tools.PROFILE_FIELDS:
        raise HTTPException(status_code=400, detail="invalid field")
    tools.add_to_profile(conn, org_id, field, value)
    return RedirectResponse(f"/orgs/{org_id}/industry?notice={quote('Added. It will be in the next check.')}#tune", status_code=303)


@router.post("/orgs/{org_id}/industry/profile")
async def save_industry_profile(
    request: Request, org_id: str, user=Depends(require_org_owner), conn=Depends(get_db),
):
    form = await request.form()
    tools.save_profile(conn, org_id, enabled=form.get("enabled") == "yes",
                       values={f: str(form.get(f) or "") for f in tools.PROFILE_FIELDS})
    return RedirectResponse(f"/orgs/{org_id}/industry?notice={quote('Saved.')}", status_code=303)


@router.post("/orgs/{org_id}/industry/run")
def run_industry_check(org_id: str, user=Depends(require_org_owner), conn=Depends(get_db)):
    if tools.ran_recently(conn, org_id, minutes=RUN_COOLDOWN_MINUTES):
        message = f"Ondatrace checked in the last {RUN_COOLDOWN_MINUTES} minutes. Try again a little later."
        return RedirectResponse(f"/orgs/{org_id}/industry?error={quote(message)}", status_code=303)
    if not tools.request_check(conn, org_id):
        if tools.check_state(conn, org_id)["requested_at"]:
            return RedirectResponse(f"/orgs/{org_id}/industry", status_code=303)
        return RedirectResponse(f"/orgs/{org_id}/industry?error={quote('Turn industry watch on first.')}", status_code=303)
    return RedirectResponse(f"/orgs/{org_id}/industry", status_code=303)


@router.post("/orgs/{org_id}/industry/items/{item_id}/status")
def set_industry_item_status(
    org_id: str, item_id: str, status: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    if status not in ("done", "dismissed"):
        raise HTTPException(status_code=400, detail="invalid status")
    try:
        uuid.UUID(item_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="not found") from None
    if not tools.set_status(conn, org_id, item_id, status):
        raise HTTPException(status_code=404, detail="not found")
    return RedirectResponse(f"/orgs/{org_id}/industry", status_code=303)
