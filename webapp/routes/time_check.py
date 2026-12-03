"""The pilot's time check (pmo_agents/pilot_time.py): a short form at the baseline, week 4 and week 8,
offered on Today when it's due."""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents import pilot_setup, pilot_time
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


def _leader(conn, org_id: str, user: dict) -> bool:
    return pilot_setup.work_role(conn, org_id, str(user["id"])) == "leader"


@router.get("/orgs/{org_id}/time-check/{checkpoint}")
def time_check_view(org_id: str, checkpoint: str, request: Request, error: str | None = None,
                    user=Depends(require_org_access), conn=Depends(get_db)):
    if checkpoint not in pilot_time.CHECKPOINTS:
        raise HTTPException(status_code=404)
    previous = pilot_time.answered(conn, org_id, str(user["id"])).get(checkpoint, {}).get("answers") or {}
    return templates.TemplateResponse(request, "time_check.html", {
        "org_id": org_id, "active_nav": "today", "checkpoint": checkpoint, "error": error,
        "questions": pilot_time.questions(checkpoint, leader=_leader(conn, org_id, user)), "previous": previous,
    })


@router.post("/orgs/{org_id}/time-check/{checkpoint}")
async def time_check_save(org_id: str, checkpoint: str, request: Request,
                          user=Depends(require_org_access), conn=Depends(get_db)):
    if checkpoint not in pilot_time.CHECKPOINTS:
        raise HTTPException(status_code=404)
    form = dict(await request.form())
    try:
        answers = pilot_time.parse(checkpoint, form, leader=_leader(conn, org_id, user))
    except ValueError as exc:
        return RedirectResponse(f"/orgs/{org_id}/time-check/{checkpoint}?error={quote(str(exc))}", status_code=303)
    pilot_time.save(conn, org_id, str(user["id"]), checkpoint, answers)
    return RedirectResponse(f"/orgs/{org_id}/today?notice={quote('Thanks. That helps show whether Ondatrace saves time.')}",
                            status_code=303)
