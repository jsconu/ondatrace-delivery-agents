"""Personal-only "My Ranking" page (confirmed with the user: no org-wide leaderboard). Shows the
logged-in user's own points, level, mascot theme, badge collection, and recent point history --
request.state.user_level is already computed by webapp/auth.py::get_current_user and picked up
automatically by every TemplateResponse via webapp/templating.py's _inject_user_level context
processor, so this route only needs to fetch the extra detail (history, badge catalog) that
context processor doesn't already carry.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from pmo_agents.gamification.badges import BADGE_CATALOG, fetch_user_badges, next_unearned_badge
from pmo_agents.gamification.levels import THEME_DISPLAY
from pmo_agents.gamification.points import fetch_point_history
from webapp import queries
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/ranking")
def ranking_view(
    org_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    earned = fetch_user_badges(conn, user["id"])
    earned_keys = {b["key"] for b in earned}
    badges = [
        {
            **b, "earned": b["key"] in earned_keys,
            "action": None if b["key"] in earned_keys else queries.badge_action_link(conn, org_id, b["key"]),
        }
        for b in BADGE_CATALOG
    ]
    upcoming = next_unearned_badge(conn, user["id"])
    history = fetch_point_history(conn, user["id"], limit=20)

    return templates.TemplateResponse(
        request, "ranking.html",
        {
            "org_id": org_id, "active_nav": "ranking", "error": error,
            "badges": badges, "upcoming_badge": upcoming, "history": history,
            "theme_display": THEME_DISPLAY,
        },
    )
