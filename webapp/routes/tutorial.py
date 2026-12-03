"""Tutorial mode (Accounts PRD, TUT-01 to TUT-04): a guided practice on the fictional Larkfield
Services refund rollout used in the template examples.

Everything happens in the browser (webapp/static/tutorial.js) on fixed sample data: no project,
memory, message, upload, write-back or AI call is ever created, so practice can't reach a real team,
its usage or its activation numbers. Anyone can open it, signed in or not. Progress is kept in the
browser per lesson version, so Back, Exit and Restart resume or reset only the learner's own example.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from pmo_agents.analytics.tools import resolve_user_id
from webapp.auth import SESSION_COOKIE_NAME
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()

LESSON_VERSION = "pm-larkfield-1"


@router.get("/tutorial")
def tutorial(request: Request, conn=Depends(get_db)):
    token = request.cookies.get(SESSION_COOKIE_NAME)
    user_id = resolve_user_id(conn, token) if token else None
    membership = None
    if user_id:
        membership = conn.execute(
            "SELECT org_id, is_owner, is_admin FROM user_orgs WHERE user_id = %s "
            "ORDER BY is_owner DESC, created_at LIMIT 1", (user_id,),
        ).fetchone()
    return templates.TemplateResponse(
        request, "tutorial.html",
        {"lesson_version": LESSON_VERSION, "signed_in": user_id is not None,
         "org_id": str(membership["org_id"]) if membership else None,
         "can_manage_team": bool(membership and (membership["is_owner"] or membership["is_admin"]))},
        headers={"Cache-Control": "no-store"},
    )
