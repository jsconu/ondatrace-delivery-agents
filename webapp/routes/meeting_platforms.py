"""Connecting Zoom, Webex and Google Meet for automatic meeting transcripts (pmo_agents/meeting_platforms).

Each person connects their own account from inside an organization; the connection is personal, and
this organization -- only this one -- starts pulling that person's finished transcripts. Same shape as
the Teams transcript sign-in (webapp/routes/calendar_oauth.py): an org-bound OAuth state, one fixed
callback per provider, and the Owner's meeting-analysis switch checked at both ends.
"""

from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.meeting_platforms import tools
from pmo_agents.meeting_platforms.base import PROVIDERS
from webapp import oauth_state
from webapp.auth import get_current_user, require_org_access
from webapp.deps import get_db, get_meeting_platform_clients, public_base_url

router = APIRouter()


def _meetings(org_id: str, *, error: str | None = None, notice: str | None = None) -> RedirectResponse:
    query = f"?error={quote(error)}" if error else f"?notice={quote(notice)}" if notice else ""
    return RedirectResponse(f"/orgs/{org_id}/meetings{query}", status_code=303)


def _redirect_uri(request: Request, provider: str) -> str:
    return f"{public_base_url(request)}/oauth/meetings/{provider}/callback"


def _analysis_on(conn, org_id: str) -> bool:
    row = conn.execute("SELECT meeting_analysis_enabled FROM orgs WHERE id = %s", (org_id,)).fetchone()
    return bool(row and row["meeting_analysis_enabled"])


@router.get("/orgs/{org_id}/meetings/connect/{provider}")
def connect_meeting_platform(org_id: str, provider: str, request: Request, purpose: str = "transcripts", finding_id: str = "", user=Depends(require_org_access),
                             conn=Depends(get_db), clients=Depends(get_meeting_platform_clients)):
    if provider not in PROVIDERS:
        raise HTTPException(status_code=404)
    name = PROVIDERS[provider]
    if purpose not in ("transcripts", "follow_up") or (purpose == "follow_up" and provider not in ("zoom","webex")):
        raise HTTPException(status_code=400, detail="Choose a supported connection purpose.")
    if purpose == "follow_up":
        from pmo_agents import mcp_messages
        if not mcp_messages.website_sender_allowed(conn,org_id,str(user["id"]),finding_id,require_suggest=False):
            raise HTTPException(status_code=403, detail="Follow-up connections need Manager and Decide permission in the enabled pilot.")
    elif not _analysis_on(conn, org_id):
        return _meetings(org_id, error=f"An Owner needs to turn meeting transcripts on before you connect {name}.")
    client = clients[provider]
    if not client.configured:
        return _meetings(org_id, error=f"{name} isn't set up on this Ondatrace site yet. "
                                       "Your Ondatrace administrator needs to add it first.")
    state_name = f"meetings_{provider}" + ("_follow_up" if purpose == "follow_up" else "")
    state = oauth_state.issue(conn, state_name, str(user["id"]), org_id=org_id)
    return RedirectResponse(client.build_authorize_url(state, _redirect_uri(request, provider)), status_code=303)


@router.get("/oauth/meetings/{provider}/callback")
def meeting_platform_callback(provider: str, request: Request, code: str | None = None, state: str | None = None,
                              error: str | None = None, user=Depends(get_current_user), conn=Depends(get_db),
                              clients=Depends(get_meeting_platform_clients)):
    if provider not in PROVIDERS:
        raise HTTPException(status_code=404)
    grant = oauth_state.consume(conn, state, (f"meetings_{provider}", f"meetings_{provider}_follow_up"), str(user["id"]))
    follow_up = grant.provider.endswith("_follow_up")
    org_id, name = str(grant.org_id), PROVIDERS[provider]
    if error or not code:
        return _meetings(org_id, error=f"{name} wasn't connected ({error or 'no code returned'}).")
    if not follow_up and not _analysis_on(conn, org_id):
        return _meetings(org_id, error="Meeting transcripts were turned off before the connection finished.")
    client = clients[provider]
    try:
        token_data = client.exchange_code_for_token(code, _redirect_uri(request, provider))
        email = client.fetch_account_email(token_data["access_token"])
        connection_id = tools.create_connection(conn, str(user["id"]), provider, token_data, email)
        if not follow_up:
            tools.enable_sync(conn, org_id, str(user["id"]), connection_id)
    except Exception as exc:  # a refused or reused code must not become a raw 500
        return _meetings(org_id, error=f"Couldn't finish connecting {name} ({type(exc).__name__}).")
    if follow_up:
        return _meetings(org_id, notice=f"{name} is connected for follow-ups. Return to your finding to send a message or schedule a meeting.")
    return _meetings(org_id, notice=f"{name} is connected. Finished meetings with a transcript will show up here "
                                    "on their own, usually within half an hour.")


@router.post("/orgs/{org_id}/meetings/platforms/{connection_id}/disconnect")
def disconnect_meeting_platform(org_id: str, connection_id: str, user=Depends(require_org_access),
                                conn=Depends(get_db)):
    if not tools.delete_connection(conn, str(user["id"]), connection_id):
        raise HTTPException(status_code=404)
    return _meetings(org_id, notice="Disconnected. Meetings already read stay, still visible only to you.")
