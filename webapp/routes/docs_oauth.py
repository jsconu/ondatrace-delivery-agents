"""Per-user Google Docs / Microsoft Word OAuth flow (Phase 55) -- mirrors
webapp/routes/calendar_oauth.py's/email_oauth.py's exact 3-phase shape, user-scoped rather than
org/project-scoped: a docs connection belongs to the logged-in user, not an org.
"""

from __future__ import annotations

import logging

from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from pmo_agents.docs_export.base import DocsClient
from pmo_agents.docs_export.tools import create_connection, delete_connection
from webapp import oauth_state
from webapp.auth import get_current_user, require_terms_accepted
from webapp.deps import get_db, get_google_docs_client, get_word_docs_client, public_base_url

router = APIRouter()
log = logging.getLogger(__name__)


def _base_url(request: Request) -> str:
    return public_base_url(request)


def _redirect_uri(request: Request, provider: str) -> str:
    return f"{_base_url(request)}/oauth/docs/{provider}/callback"


def _initiate_connect(request, provider: str, user, conn, docs_client: DocsClient):
    if not docs_client.configured:
        name = {'google': 'Google Docs', 'microsoft': 'Word'}[provider]
        message = quote(f"{name} isn't set up on this Ondatrace site yet, so it can't be connected. "
                        "Your Ondatrace administrator needs to add it first.")
        return RedirectResponse(url=f"/docs?error={message}", status_code=303)
    state = oauth_state.issue(conn, f"docs_{provider}", str(user["id"]))
    authorize_url = docs_client.build_authorize_url(state, _redirect_uri(request, provider))
    return RedirectResponse(url=authorize_url, status_code=303)


def _finish_callback(request, provider: str, code, state, error, user, conn, docs_client: DocsClient):
    oauth_state.consume(conn, state, f"docs_{provider}", str(user["id"]))

    if error or not code:
        message = quote(f"Docs connection was not completed ({error or 'no code returned'}).")
        return RedirectResponse(url=f"/docs?error={message}", status_code=303)

    try:
        token_data = docs_client.exchange_code_for_token(code, _redirect_uri(request, provider))
        account_email = docs_client.fetch_account_email(token_data["access_token"])
    except Exception as exc:
        log.warning("%s failed", 'docs_oauth', exc_info=exc)  # provider detail stays in the log, not the URL
        # Mirrors calendar_oauth's/email_oauth's own external-API failure handling -- a real
        # rejection (expired/reused code, misconfigured client secret) must never surface as a raw 500.
        message = quote(f"Could not complete the docs connection. Try again in a moment.")
        return RedirectResponse(url=f"/docs?error={message}", status_code=303)

    create_connection(conn, user["id"], provider, token_data, account_email)
    return RedirectResponse(url="/docs?connected=1", status_code=303)


@router.get("/docs/connect/google")
def google_docs_connect(
    request: Request, user=Depends(require_terms_accepted), conn=Depends(get_db),
    docs_client: DocsClient = Depends(get_google_docs_client),
):
    return _initiate_connect(request, "google", user, conn, docs_client)


@router.get("/oauth/docs/google/callback")
def google_docs_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    docs_client: DocsClient = Depends(get_google_docs_client),
):
    return _finish_callback(request, "google", code, state, error, user, conn, docs_client)


@router.get("/docs/connect/microsoft")
def microsoft_docs_connect(
    request: Request, user=Depends(require_terms_accepted), conn=Depends(get_db),
    docs_client: DocsClient = Depends(get_word_docs_client),
):
    return _initiate_connect(request, "microsoft", user, conn, docs_client)


@router.get("/oauth/docs/microsoft/callback")
def microsoft_docs_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    docs_client: DocsClient = Depends(get_word_docs_client),
):
    return _finish_callback(request, "microsoft", code, state, error, user, conn, docs_client)


@router.post("/docs/{connection_id}/disconnect")
def docs_disconnect(
    connection_id: str, user=Depends(require_terms_accepted), conn=Depends(get_db),
):
    delete_connection(conn, user["id"], connection_id)
    return RedirectResponse(url="/docs", status_code=303)
