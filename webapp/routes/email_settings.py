"""The per-user "My Email" settings page (Phase 54) -- lists which providers are connected and lets
a user connect/disconnect each. There is deliberately no ad-hoc compose form: the only way this app
sends email is an approved Comms draft, which goes through that path's own send checks. Gated by
require_terms_accepted, not require_org_access -- same shape as /calendar and /help: a personal,
non-org-scoped page. Deliberately kept as its own separate settings page (not merged into
/calendar) -- each feature stays independently shippable.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from pmo_agents.email_sync.tools import fetch_connections_for_user
from webapp.auth import require_terms_accepted, require_not_free_only
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/email")
def email_settings_view(
    request: Request, error: str | None = None, connected: str | None = None,
    user=Depends(require_terms_accepted), conn=Depends(get_db),
):
    require_not_free_only(conn, user["id"])
    connections = fetch_connections_for_user(conn, user["id"])
    connected_providers = {c["provider"] for c in connections}
    return templates.TemplateResponse(
        request, "email_settings.html",
        {
            "connections": connections, "connected_providers": connected_providers,
            "error": error, "just_connected": bool(connected),
        },
    )

