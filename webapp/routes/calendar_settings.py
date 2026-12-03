"""The per-user "My Calendar" settings page (Phase 53) -- lists which providers are connected,
lets a user connect/disconnect each. Gated by require_terms_accepted, not require_org_access --
same shape as /help (webapp/routes/help.py): a personal, non-org-scoped page.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from pmo_agents.calendar_sync.tools import fetch_connections_for_user
from webapp.auth import require_terms_accepted, require_not_free_only
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/calendar")
def calendar_settings_view(
    request: Request, error: str | None = None, connected: str | None = None,
    user=Depends(require_terms_accepted), conn=Depends(get_db),
):
    require_not_free_only(conn, user["id"])
    connections = fetch_connections_for_user(conn, user["id"])
    connected_providers = {c["provider"] for c in connections}
    return templates.TemplateResponse(
        request, "calendar_settings.html",
        {
            "connections": connections, "connected_providers": connected_providers,
            "error": error, "just_connected": bool(connected),
        },
    )
