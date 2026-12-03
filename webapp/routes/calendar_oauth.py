"""Per-user Google Calendar / Microsoft (Graph) OAuth flow (Phase 53) -- mirrors
webapp/routes/slack_oauth.py's exact 3-phase shape (connect -> one static-path callback ->
finish), but user-scoped rather than org/project-scoped: no org_id/project_id anywhere in these
routes, since a calendar connection belongs to the logged-in user, not an org.

Two providers means two connect routes and two callback routes (one static path each -- each
vendor's own OAuth app dashboard needs its own fixed redirect URI), rather than one dynamic
dispatcher, matching this codebase's own preference for an explicit route per case over dynamic
dispatch (see slack_oauth.py's own project-scoped vs. signal-scoped route pairs).
"""

from __future__ import annotations

import logging

from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.calendar_sync.base import CalendarClient
from pmo_agents.calendar_sync.tools import create_connection, delete_connection, enable_transcript_sync
from webapp import oauth_state
from webapp.auth import get_current_user, require_terms_accepted
from webapp.deps import get_db, get_google_calendar_client, get_microsoft_calendar_client, public_base_url

router = APIRouter()
log = logging.getLogger(__name__)


def _base_url(request: Request) -> str:
    return public_base_url(request)


def _redirect_uri(request: Request, provider: str) -> str:
    return f"{_base_url(request)}/oauth/calendar/{provider}/callback"


def _transcript_redirect_uri(request: Request) -> str:
    return f"{_base_url(request)}/oauth/calendar/microsoft/transcripts/callback"


def _initiate_connect(request, provider: str, user, conn, calendar_client: CalendarClient):
    if not calendar_client.configured:
        name = {'google': 'Google Calendar', 'microsoft': 'Outlook Calendar'}[provider]
        message = quote(f"{name} isn't set up on this Ondatrace site yet, so it can't be connected. "
                        "Your Ondatrace administrator needs to add it first.")
        return RedirectResponse(url=f"/calendar?error={message}", status_code=303)
    state = oauth_state.issue(conn, f"calendar_{provider}", str(user["id"]))
    authorize_url = calendar_client.build_authorize_url(state, _redirect_uri(request, provider))
    return RedirectResponse(url=authorize_url, status_code=303)


def _finish_callback(request, provider: str, code, state, error, user, conn, calendar_client: CalendarClient):
    oauth_state.consume(conn, state, f"calendar_{provider}", str(user["id"]))

    if error or not code:
        message = quote(f"Calendar connection was not completed ({error or 'no code returned'}).")
        return RedirectResponse(url=f"/calendar?error={message}", status_code=303)

    try:
        token_data = calendar_client.exchange_code_for_token(code, _redirect_uri(request, provider))
        account_email = calendar_client.fetch_account_email(token_data["access_token"])
    except Exception as exc:
        log.warning("%s failed", 'calendar_oauth', exc_info=exc)  # provider detail stays in the log, not the URL
        # Mirrors slack_callback's own external-API failure handling -- a real rejection (expired/
        # reused code, misconfigured client secret) must never surface as a raw 500.
        message = quote(f"Could not complete the calendar connection. Try again in a moment.")
        return RedirectResponse(url=f"/calendar?error={message}", status_code=303)

    create_connection(conn, user["id"], provider, token_data, account_email)
    return RedirectResponse(url="/calendar?connected=1", status_code=303)


@router.get("/calendar/connect/google")
def google_calendar_connect(
    request: Request, user=Depends(require_terms_accepted), conn=Depends(get_db),
    calendar_client: CalendarClient = Depends(get_google_calendar_client),
):
    return _initiate_connect(request, "google", user, conn, calendar_client)


@router.get("/oauth/calendar/google/callback")
def google_calendar_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    calendar_client: CalendarClient = Depends(get_google_calendar_client),
):
    return _finish_callback(request, "google", code, state, error, user, conn, calendar_client)


@router.get("/calendar/connect/microsoft")
def microsoft_calendar_connect(
    request: Request, user=Depends(require_terms_accepted), conn=Depends(get_db),
    calendar_client: CalendarClient = Depends(get_microsoft_calendar_client),
):
    return _initiate_connect(request, "microsoft", user, conn, calendar_client)


@router.get("/oauth/calendar/microsoft/callback")
def microsoft_calendar_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    calendar_client: CalendarClient = Depends(get_microsoft_calendar_client),
):
    return _finish_callback(request, "microsoft", code, state, error, user, conn, calendar_client)


@router.post("/calendar/{connection_id}/disconnect")
def calendar_disconnect(
    connection_id: str, user=Depends(require_terms_accepted), conn=Depends(get_db),
):
    delete_connection(conn, user["id"], connection_id)
    return RedirectResponse(url="/calendar", status_code=303)


@router.get("/orgs/{org_id}/meetings/connect-microsoft")
def microsoft_transcript_connect(
    org_id: str, request: Request, user=Depends(require_terms_accepted), conn=Depends(get_db),
    calendar_client: CalendarClient = Depends(get_microsoft_calendar_client),
):
    """Explicit re-consent for transcript scopes, bound to exactly one organization."""
    membership = conn.execute(
        "SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user["id"])
    ).fetchone()
    if membership is None:
        raise HTTPException(status_code=403, detail="You do not belong to this organization.")
    if user.get("is_operator"):  # privacy boundary (AGENTS.md)
        raise HTTPException(status_code=403, detail="Operator accounts can't open a team's workspace. Sign in with your everyday account.")
    enabled = conn.execute(
        "SELECT meeting_analysis_enabled FROM orgs WHERE id = %s", (org_id,)
    ).fetchone()
    if not enabled or not enabled["meeting_analysis_enabled"]:
        message = quote("An Owner needs to turn meeting analysis on before you connect Teams transcripts.")
        return RedirectResponse(url=f"/orgs/{org_id}/meetings?error={message}", status_code=303)
    if not calendar_client.configured:
        message = quote("Microsoft Calendar isn't set up on this Ondatrace site yet.")
        return RedirectResponse(url=f"/orgs/{org_id}/meetings?error={message}", status_code=303)
    build = getattr(calendar_client, "build_transcript_authorize_url", None)
    if build is None:
        message = quote("This Microsoft connection does not support transcript consent yet.")
        return RedirectResponse(url=f"/orgs/{org_id}/meetings?error={message}", status_code=303)

    state = oauth_state.issue(conn, "calendar_microsoft_transcripts", str(user["id"]), org_id=org_id)
    return RedirectResponse(
        url=build(state, _transcript_redirect_uri(request)), status_code=303
    )


@router.get("/oauth/calendar/microsoft/transcripts/callback")
def microsoft_transcript_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    calendar_client: CalendarClient = Depends(get_microsoft_calendar_client),
):
    grant = oauth_state.consume(conn, state, "calendar_microsoft_transcripts", str(user["id"]))
    org_id = str(grant.org_id)
    if error or not code:
        message = quote(f"Teams transcript connection was not completed ({error or 'no code returned'}).")
        return RedirectResponse(url=f"/orgs/{org_id}/meetings?error={message}", status_code=303)
    org = conn.execute("SELECT meeting_analysis_enabled FROM orgs WHERE id = %s", (org_id,)).fetchone()
    if not org or not org["meeting_analysis_enabled"]:
        message = quote("Meeting analysis was turned off before the connection completed.")
        return RedirectResponse(url=f"/orgs/{org_id}/meetings?error={message}", status_code=303)

    try:
        exchange = getattr(calendar_client, "exchange_transcript_code_for_token")
        token_data = exchange(code, _transcript_redirect_uri(request))
        account_email = calendar_client.fetch_account_email(token_data["access_token"])
        connection_id = create_connection(
            conn, user["id"], "microsoft", token_data, account_email, transcripts_enabled=True,
        )
        enable_transcript_sync(conn, org_id, user["id"], connection_id)
    except Exception as exc:
        log.warning("%s failed", 'calendar_oauth', exc_info=exc)  # provider detail stays in the log, not the URL
        message = quote(f"Could not complete the Teams transcript connection. Try again in a moment.")
        return RedirectResponse(url=f"/orgs/{org_id}/meetings?error={message}", status_code=303)

    message = quote("Teams transcript sync is connected for this organization.")
    return RedirectResponse(url=f"/orgs/{org_id}/meetings?notice={message}", status_code=303)
