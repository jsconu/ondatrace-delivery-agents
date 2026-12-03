"""The Atari-Adventure-style quest that gates a gamification level's theme (confirmed with the
user: reaching the point threshold only reveals a theme, it doesn't activate it -- see
pmo_agents.gamification.levels's own module docstring). One shared maze-crawl engine, re-skinned
per theme client-side by webapp/static/quest.js reading the pending theme's color from
THEME_DISPLAY. No server-side gameplay simulation -- the win condition (reach the goal) is decided
entirely client-side and reported via one POST, matching this app's existing trust model (no
anti-cheat exists anywhere else in this codebase either).
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from pmo_agents.gamification.levels import THEME_DISPLAY, win_quest
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/quest")
def quest_view(org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    user_level = getattr(request.state, "user_level", None)
    pending_level = user_level["pending_level"] if user_level else None
    pending_theme = user_level["pending_theme"] if user_level else None
    if pending_level is None:
        message = "No quest is available right now. Earn more points first."
        return RedirectResponse(url=f"/orgs/{org_id}/ranking?error={quote(message)}", status_code=303)
    return templates.TemplateResponse(
        request, "quest.html",
        {
            "org_id": org_id, "active_nav": "ranking",
            "pending_level": pending_level, "pending_theme": pending_theme,
            "theme_display": THEME_DISPLAY.get(pending_theme) if pending_theme else None,
        },
    )


@router.post("/orgs/{org_id}/quest/win")
def quest_win_view(
    org_id: str, level: int = Form(...), user=Depends(require_org_access), conn=Depends(get_db),
):
    result = win_quest(conn, user["id"], level)
    # A genuine NEW win (not a resubmit of an already-unlocked level) routes through the free
    # merch claim flow instead of straight to Ranking -- the reward is the whole point of winning.
    # confetti fires on that same redirect (never on a resubmit of an already-unlocked level).
    if result["unlocked"] and not result["already_unlocked"]:
        return RedirectResponse(url=f"/orgs/{org_id}/merch/claim/{level}?quest_won=1", status_code=303)
    return RedirectResponse(url=f"/orgs/{org_id}/ranking", status_code=303)
