"""Per-user Gmail / Microsoft (Graph mail) OAuth flow (Phase 54) -- mirrors
webapp/routes/calendar_oauth.py's exact 3-phase shape (connect -> one static-path callback per
provider -> finish), user-scoped rather than org/project-scoped: an email connection belongs to
the logged-in user, not an org.
"""

from __future__ import annotations

import logging

from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from pmo_agents.email_sync.base import EmailClient
from pmo_agents.email_sync.tools import create_connection, delete_connection
from webapp import oauth_state
from webapp.auth import get_current_user, require_terms_accepted
from webapp.deps import get_db, get_gmail_client, get_outlook_client, public_base_url

router = APIRouter()
log = logging.getLogger(__name__)


def _base_url(request: Request) -> str:
    return public_base_url(request)


def _redirect_uri(request: Request, provider: str) -> str:
    return f"{_base_url(request)}/oauth/email/{provider}/callback"


def _initiate_connect(request, provider: str, user, conn, email_client: EmailClient):
    if not email_client.configured:
        name = {'google': 'Gmail', 'microsoft': 'Outlook'}[provider]
        message = quote(f"{name} isn't set up on this Ondatrace site yet, so it can't be connected. "
                        "Your Ondatrace administrator needs to add it first.")
        return RedirectResponse(url=f"/email?error={message}", status_code=303)
    state = oauth_state.issue(conn, f"email_{provider}", str(user["id"]))
    authorize_url = email_client.build_authorize_url(state, _redirect_uri(request, provider))
    return RedirectResponse(url=authorize_url, status_code=303)


def _finish_callback(request, provider: str, code, state, error, user, conn, email_client: EmailClient):
    oauth_state.consume(conn, state, f"email_{provider}", str(user["id"]))

    if error or not code:
        message = quote(f"Email connection was not completed ({error or 'no code returned'}).")
        return RedirectResponse(url=f"/email?error={message}", status_code=303)

    try:
        token_data = email_client.exchange_code_for_token(code, _redirect_uri(request, provider))
        account_email = email_client.fetch_account_email(token_data["access_token"])
    except Exception as exc:
        log.warning("%s failed", 'email_oauth', exc_info=exc)  # provider detail stays in the log, not the URL
        # Mirrors calendar_oauth's own external-API failure handling -- a real rejection (expired/
        # reused code, misconfigured client secret) must never surface as a raw 500.
        message = quote(f"Could not complete the email connection. Try again in a moment.")
        return RedirectResponse(url=f"/email?error={message}", status_code=303)

    create_connection(conn, user["id"], provider, token_data, account_email)
    return RedirectResponse(url="/email?connected=1", status_code=303)


@router.get("/email/connect/google")
def google_email_connect(
    request: Request, user=Depends(require_terms_accepted), conn=Depends(get_db),
    email_client: EmailClient = Depends(get_gmail_client),
):
    return _initiate_connect(request, "google", user, conn, email_client)


@router.get("/oauth/email/google/callback")
def google_email_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    email_client: EmailClient = Depends(get_gmail_client),
):
    return _finish_callback(request, "google", code, state, error, user, conn, email_client)


@router.get("/email/connect/microsoft")
def microsoft_email_connect(
    request: Request, user=Depends(require_terms_accepted), conn=Depends(get_db),
    email_client: EmailClient = Depends(get_outlook_client),
):
    return _initiate_connect(request, "microsoft", user, conn, email_client)


@router.get("/oauth/email/microsoft/callback")
def microsoft_email_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    email_client: EmailClient = Depends(get_outlook_client),
):
    return _finish_callback(request, "microsoft", code, state, error, user, conn, email_client)


@router.post("/email/{connection_id}/disconnect")
def email_disconnect(
    connection_id: str, user=Depends(require_terms_accepted), conn=Depends(get_db),
):
    delete_connection(conn, user["id"], connection_id)
    return RedirectResponse(url="/email", status_code=303)
