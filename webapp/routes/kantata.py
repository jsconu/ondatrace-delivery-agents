"""Connect Kantata OX as a read-only source (pmo_agents/connectors/kantata.py)."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.kantata import parse_workspace_ids
from pmo_agents.connectors.signal_sync import sync_native_signals
from pmo_agents.connectors.tools import create_org_connector
from webapp.auth import require_org_access
from webapp.deps import get_db
from webapp.templating import templates

router = APIRouter()


@router.get("/orgs/{org_id}/sources/kantata/connect")
def kantata_connect_view(
    org_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    return templates.TemplateResponse(
        request, "kantata_connect.html", {"org_id": org_id, "active_nav": "sources", "error": error},
    )


@router.post("/orgs/{org_id}/sources/kantata/connect")
def kantata_connect_submit(
    org_id: str,
    access_token: str = Form(...),
    workspace_ids: str = Form(""),
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    """Validated by completing the first bounded read before the connection is kept. The token is
    stored encrypted; the evidence is personal to the connecting member."""
    back = f"/orgs/{org_id}/sources/kantata/connect"
    token = access_token.strip()
    if not token:
        return RedirectResponse(url=f"{back}?error={quote('A Kantata API token is required.')}", status_code=303)
    try:
        ids = parse_workspace_ids(workspace_ids)
    except ValueError as exc:
        return RedirectResponse(url=f"{back}?error={quote(str(exc))}", status_code=303)
    try:
        with conn.transaction():
            connector_id = create_org_connector(
                conn, org_id, None, "kantata_signal", "signal",
                config={"owner_user_id": str(user["id"]), "workspace_ids": ids},
                credentials={"access_token": token},
                display_name="Kantata",
            )
            result = sync_native_signals(conn, org_id, connector_id, actor_user_id=str(user["id"]))
    except (ConnectorError, ValueError):
        # Never surface provider response bodies or the token. The transaction drops the
        # half-created connection when the first read fails.
        return RedirectResponse(
            url=f"{back}?error={quote('Could not read Kantata with that token. Check the token and project IDs.')}",
            status_code=303,
        )
    count = int(result.get("messages_created") or 0)
    if result["sync_complete"]:
        message = (
            f"Connected Kantata and read {count} new signal{'s' if count != 1 else ''}. "
            "Organize the new evidence when you're ready."
            if count else "Connected Kantata. Nothing new was found on the first read."
        )
    else:
        message = (
            f"Connected Kantata and read {count} signals so far. The rest is read in the background "
            "over the next few syncs."
        )
    return RedirectResponse(url=f"/orgs/{org_id}/sources?message={quote(message)}#organize-signals", status_code=303)
