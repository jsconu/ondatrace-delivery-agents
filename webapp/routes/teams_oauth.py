"""Connect one Teams channel as a read-only source: sign in with Microsoft, then pick the channel.

The sign-in creates the connection switched off and holding only the encrypted tokens; choosing a
channel completes it and runs the first read. A connection whose first read fails stays switched
off, so nothing half-set-up is ever synced. Each channel is its own connection; signing in again
adds another.
"""
from __future__ import annotations

import uuid
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.signal_sync import sync_native_signals
from pmo_agents.connectors.teams_oauth import TeamsOAuthClient, credentials_from_token, needs_refresh
from pmo_agents.connectors.teams_oauth import renew as renew_teams
from pmo_agents.connectors.tools import (
    create_org_connector, fetch_connector_row, set_connector_config_and_enable,
)
from webapp import oauth_state
from webapp.auth import get_current_user, require_org_access
from webapp.deps import get_db, get_teams_oauth_client, public_base_url
from webapp.templating import templates

router = APIRouter()
NOT_SET_UP = "Teams sign-in isn't set up on this Ondatrace site yet."
NEEDS_ADMIN = (
    "Your Microsoft 365 administrator needs to approve Ondatrace before it can read Teams channels. "
    "Send them the approval note from your Ondatrace contact, then connect again."
)


def _redirect_uri(request: Request) -> str:
    return f"{public_base_url(request)}/oauth/teams/callback"


def _back(org_id: str, error: str) -> RedirectResponse:
    return RedirectResponse(url=f"/orgs/{org_id}/sources/teams/connect?error={quote(error)}", status_code=303)


@router.get("/orgs/{org_id}/sources/teams/connect")
def teams_connect_view(
    org_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
    oauth_client: TeamsOAuthClient = Depends(get_teams_oauth_client),
):
    return templates.TemplateResponse(request, "teams_connect.html", {
        "org_id": org_id, "active_nav": "sources", "error": error, "configured": oauth_client.configured,
    })


@router.get("/orgs/{org_id}/sources/teams/oauth")
def teams_oauth_start(
    org_id: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db),
    oauth_client: TeamsOAuthClient = Depends(get_teams_oauth_client),
):
    if not oauth_client.configured:
        return _back(org_id, NOT_SET_UP)
    state = oauth_state.issue(conn, "teams_signal", str(user["id"]), org_id=org_id)
    return RedirectResponse(url=oauth_client.build_authorize_url(state, _redirect_uri(request)), status_code=303)


@router.get("/oauth/teams/callback")
def teams_oauth_callback(
    request: Request,
    code: str | None = None, state: str | None = None,
    error: str | None = None, error_description: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    oauth_client: TeamsOAuthClient = Depends(get_teams_oauth_client),
):
    grant = oauth_state.consume(conn, state, "teams_signal", str(user["id"]))
    org_id = str(grant.org_id)
    if error or not code:
        # AADSTS65001 / AADSTS90094: the organization requires an administrator to approve the app.
        detail = f"{error or ''} {error_description or ''}"
        if "consent" in detail.lower() or "AADSTS65001" in detail or "AADSTS90094" in detail:
            return _back(org_id, NEEDS_ADMIN)
        return _back(org_id, "The Microsoft sign-in wasn't completed. Try again.")
    try:
        credentials = credentials_from_token(oauth_client.exchange_code_for_token(code, _redirect_uri(request)))
    except ConnectorError:
        return _back(org_id, "Microsoft didn't complete the sign-in. Try again.")
    connector_id = create_org_connector(
        conn, org_id, None, "teams_signal", "signal",
        config={"owner_user_id": str(user["id"]), "auth_mode": "oauth"},
        credentials=credentials, enabled=False, display_name="Teams",
    )
    return RedirectResponse(url=f"/orgs/{org_id}/sources/teams/{connector_id}/channel", status_code=303)


def _pending_connection(conn, org_id: str, connector_id: str, user: dict) -> dict:
    """The signing-in member's own Teams connection that still needs its channel, or 404."""
    try:
        uuid.UUID(connector_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Teams connection not found") from None
    row = fetch_connector_row(conn, org_id, connector_id)
    if (row is None or row["connector_type"] != "teams_signal" or row["enabled"]
            or (row["config"] or {}).get("channel_id")
            or str((row["config"] or {}).get("owner_user_id")) != str(user["id"])):
        raise HTTPException(status_code=404, detail="Teams connection not found")
    return row


def _channels(conn, org_id: str, row: dict, oauth_client: TeamsOAuthClient) -> list[dict]:
    credentials = row["credentials"]
    if needs_refresh(credentials):
        credentials = renew_teams(conn, org_id, str(row["id"]), oauth_client)
    return oauth_client.list_channels(credentials["access_token"])


@router.get("/orgs/{org_id}/sources/teams/{connector_id}/channel")
def teams_channel_view(
    org_id: str, connector_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
    oauth_client: TeamsOAuthClient = Depends(get_teams_oauth_client),
):
    row = _pending_connection(conn, org_id, connector_id, user)
    try:
        channels = _channels(conn, org_id, row, oauth_client)
    except (ConnectorError, KeyError):
        return _back(org_id, "Couldn't list your Teams channels. Connect Teams again.")
    return templates.TemplateResponse(request, "teams_channel.html", {
        "org_id": org_id, "active_nav": "sources", "connector_id": connector_id,
        "channels": channels, "error": error,
    })


@router.post("/orgs/{org_id}/sources/teams/{connector_id}/channel")
def teams_channel_submit(
    org_id: str, connector_id: str, channel: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db),
    oauth_client: TeamsOAuthClient = Depends(get_teams_oauth_client),
):
    row = _pending_connection(conn, org_id, connector_id, user)
    here = f"/orgs/{org_id}/sources/teams/{connector_id}/channel"
    try:
        channels = _channels(conn, org_id, row, oauth_client)
    except (ConnectorError, KeyError):
        return _back(org_id, "Couldn't list your Teams channels. Connect Teams again.")
    # Only a channel Microsoft just listed for this member, never ids taken from the form as-is.
    chosen = next((c for c in channels if f"{c['team_id']}|{c['channel_id']}" == channel), None)
    if chosen is None:
        return RedirectResponse(url=f"{here}?error={quote('Choose one of your channels.')}", status_code=303)
    try:
        with conn.transaction():
            set_connector_config_and_enable(conn, connector_id, {
                **(row["config"] or {}),
                "team_id": chosen["team_id"], "team_name": chosen["team_name"],
                "channel_id": chosen["channel_id"], "channel_name": chosen["channel_name"],
            })
            result = sync_native_signals(conn, org_id, connector_id, actor_user_id=str(user["id"]),
                                         teams_oauth_client=oauth_client)
    except (ConnectorError, ValueError):
        return RedirectResponse(
            url=f"{here}?error={quote('Could not read that channel. Check you can open it in Teams, then try again.')}",
            status_code=303,
        )
    count = int(result.get("messages_created") or 0)
    name = f"{chosen['team_name']} · {chosen['channel_name']}"
    if result["sync_complete"]:
        message = (f"Connected {name} and read {count} new channel signal{'s' if count != 1 else ''}. "
                   "Organize the new evidence when you're ready."
                   if count else f"Connected {name}. No new channel messages were found on the first read.")
    else:
        message = f"Connected {name} and read {count} signals so far. The rest is read over the next few syncs."
    return RedirectResponse(url=f"/orgs/{org_id}/sources?message={quote(message)}#organize-signals", status_code=303)
