"""Banana Duel -- a small Gorillas (QBasic, 1991)-style two-player artillery game, played hot-seat
in one browser tab. Purely for fun: no points, no persistence, no server-side gameplay simulation
-- the entire game (skyline generation, physics, collision, win condition) runs client-side in
webapp/static/gorillas.js, matching quest.js's own existing trust model for canvas-based games in
this app.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from webapp.auth import require_org_access
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/gorillas")
def gorillas_view(org_id: str, request: Request, user=Depends(require_org_access)):
    return templates.TemplateResponse(
        request, "gorillas.html", {"org_id": org_id, "active_nav": "ranking"},
    )
