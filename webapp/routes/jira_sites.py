"""Connect a whole Jira site from Sources and import the projects a person picks
(pmo_agents/jira_import.py). Owners only: the connection reads every project it can see, and
importing creates projects for the whole organization.

Connecting is one click when Atlassian sign-in is set up (Connect -> Accept on Atlassian's screen ->
the project list); the email-and-API-token form stays as a fallback."""

from __future__ import annotations

from urllib.parse import quote

import sentry_sdk
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents import jira_import
from pmo_agents import write_back
from pmo_agents.connectors.atlassian_oauth import WRITE_SCOPES, AtlassianOAuthClient
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.encryption import EncryptionKeyMissingError
from webapp import oauth_state
from webapp.auth import get_current_user, require_org_access, require_org_owner
from webapp.deps import get_atlassian_oauth_client, get_db, public_base_url
from webapp.templating import templates

router = APIRouter()


def _import_url(org_id: str, site_id: str) -> str:
    return f"/orgs/{org_id}/sources/jira/{site_id}/import"


# Shown when Ondatrace itself can't store the token; the cause goes to Sentry and the health check.
_CANT_STORE = "Ondatrace can't save connections right now. The Ondatrace team has been told; please try again later."


def _connect_form(request: Request, org_id: str, error: str | None = None, site_url: str = "", email: str = ""):
    return templates.TemplateResponse(request, "jira_site_connect.html", {
        "org_id": org_id, "active_nav": "sources", "error": error, "site_url": site_url, "email": email,
        "sign_in_available": AtlassianOAuthClient().configured,
    })


def _redirect_uri(request: Request) -> str:
    base = public_base_url(request)
    return f"{base}/oauth/atlassian/callback"


@router.get("/orgs/{org_id}/sources/jira/connect")
def jira_site_connect(
    org_id: str, request: Request, use_token: bool = False, user=Depends(require_org_owner), conn=Depends(get_db),
    oauth_client: AtlassianOAuthClient = Depends(get_atlassian_oauth_client),
):
    """One click: straight to Atlassian's sign-in when it's set up; otherwise (or on request) the
    email-and-token form."""
    if use_token or not oauth_client.configured:
        return _connect_form(request, org_id)
    state = oauth_state.issue(conn, "atlassian", str(user["id"]), org_id=org_id)
    return RedirectResponse(oauth_client.build_authorize_url(state, _redirect_uri(request)), status_code=303)


@router.get("/orgs/{org_id}/sources/jira/connect-mine")
def jira_connect_mine(
    org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db),
    oauth_client: AtlassianOAuthClient = Depends(get_atlassian_oauth_client),
):
    """Any member: sign in with your own Atlassian account so changes you approve can update Jira as
    you. Asks Atlassian for write access, which the organization's read-only connection never has."""
    if not oauth_client.configured:
        message = "Atlassian sign-in isn't set up on this Ondatrace site yet."
        return RedirectResponse(f"/orgs/{org_id}/today?error={quote(message)}", status_code=303)
    state = oauth_state.issue(conn, "atlassian_personal", str(user["id"]), org_id=org_id)
    return RedirectResponse(oauth_client.build_authorize_url(state, _redirect_uri(request), WRITE_SCOPES), status_code=303)


@router.post("/orgs/{org_id}/sources/jira/write-back")
def jira_write_back_switch(
    org_id: str, enabled: str = Form(...), user=Depends(require_org_owner), conn=Depends(get_db),
):
    """Owners: let approved changes update Jira (each one still asks the approver, and goes as them)."""
    on = enabled == "on"
    write_back.set_write_back(conn, org_id, "jira", on, str(user["id"]))
    message = ("Approved changes can now update Jira. Each approval asks first, and the change goes to Jira as "
               "the person who approved it." if on else "Approved changes no longer update Jira.")
    return RedirectResponse(f"/orgs/{org_id}/sources?message={quote(message)}", status_code=303)


@router.get("/oauth/atlassian/callback")
def atlassian_oauth_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    oauth_client: AtlassianOAuthClient = Depends(get_atlassian_oauth_client),
):
    grant = oauth_state.consume(conn, state, ("atlassian", "atlassian_personal"), str(user["id"]))
    org_id = str(grant.org_id)
    sources = f"/orgs/{org_id}/sources"
    if error or not code:
        message = ("Jira wasn't connected: the Atlassian sign-in was cancelled." if error == "access_denied"
                   else "Jira wasn't connected. Try Connect again.")
        return RedirectResponse(f"{sources}?error={quote(message)}", status_code=303)
    try:
        tokens = oauth_client.exchange_code(code, _redirect_uri(request))
        sites = oauth_client.jira_sites(tokens["access_token"])
        personal = grant.provider == "atlassian_personal"
        with conn.transaction():
            if personal:
                site_ids = jira_import.connect_personal(conn, org_id, str(user["id"]), sites, tokens)
            else:
                site_ids = jira_import.connect_signed_in_sites(conn, org_id, str(user["id"]), sites, tokens)
    except ConnectorError as exc:
        return RedirectResponse(f"{sources}?error={quote(str(exc))}", status_code=303)
    except EncryptionKeyMissingError as exc:
        sentry_sdk.capture_exception(exc)
        return RedirectResponse(f"{sources}?error={quote(_CANT_STORE)}", status_code=303)
    if not site_ids:
        message = "Your Atlassian account didn't allow Ondatrace into any Jira site. Try Connect again and choose a site."
        return RedirectResponse(f"{sources}?error={quote(message)}", status_code=303)
    if personal:
        message = "Your Jira account is connected. When you approve a change to a Jira issue, you can update Jira too."
        return RedirectResponse(f"/orgs/{org_id}/today?notice={quote(message)}", status_code=303)
    if len(site_ids) > 1:
        message = f"Connected {len(site_ids)} Jira sites. Choose Import projects on each."
        return RedirectResponse(f"{sources}?message={quote(message)}", status_code=303)
    return RedirectResponse(_import_url(org_id, site_ids[0]), status_code=303)


@router.post("/orgs/{org_id}/sources/jira/connect")
def jira_site_connect_submit(
    org_id: str, request: Request, site_url: str = Form(...), email: str = Form(...), api_token: str = Form(...),
    user=Depends(require_org_owner), conn=Depends(get_db),
):
    """On a problem the form is shown again with the address and email kept (never the token)."""
    try:
        with conn.transaction():
            site_id = jira_import.connect_site(conn, org_id, str(user["id"]), site_url, email, api_token)
    except (ValueError, ConnectorError) as exc:
        return _connect_form(request, org_id, str(exc), site_url, email)
    except EncryptionKeyMissingError as exc:
        sentry_sdk.capture_exception(exc)
        return _connect_form(request, org_id, _CANT_STORE, site_url, email)
    return RedirectResponse(_import_url(org_id, site_id), status_code=303)


@router.get("/orgs/{org_id}/sources/jira/{site_id}/import")
def jira_site_import_view(
    org_id: str, site_id: str, request: Request, user=Depends(require_org_owner), conn=Depends(get_db),
):
    try:
        offer = jira_import.import_choices(conn, org_id, site_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="not found") from None
    except ConnectorError as exc:
        return templates.TemplateResponse(request, "jira_site_import.html", {
            "org_id": org_id, "active_nav": "sources", "site_id": site_id, "error": str(exc), "offer": None,
        })
    return templates.TemplateResponse(request, "jira_site_import.html", {
        "org_id": org_id, "active_nav": "sources", "site_id": site_id, "error": None, "offer": offer,
    })


@router.post("/orgs/{org_id}/sources/jira/{site_id}/import")
async def jira_site_import_submit(
    org_id: str, site_id: str, request: Request, user=Depends(require_org_owner), conn=Depends(get_db),
):
    form = await request.form()
    actions = {
        str(name)[len("action_"):]: str(value)
        for name, value in form.multi_items() if str(name).startswith("action_")
    }
    try:
        result = jira_import.import_projects(conn, org_id, site_id, actions, str(user["id"]))
    except ValueError:
        raise HTTPException(status_code=404, detail="not found") from None
    except ConnectorError as exc:
        return RedirectResponse(f"{_import_url(org_id, site_id)}?error={quote(str(exc))}", status_code=303)
    done, failed = result["imported"], result["failed"]
    parts = []
    if done:
        issues = sum(d["issues"] for d in done)
        parts.append(f"Imported {len(done)} Jira project{'' if len(done) == 1 else 's'} with {issues} "
                     f"issue{'' if issues == 1 else 's'}. They sync every 15 minutes from now on.")
    for f in failed:
        parts.append(f"{f['name']} ({f['key']}) wasn't imported: {f['reason']}")
    message = " ".join(parts) or "Nothing was imported. Skipped projects won't be suggested again."
    return RedirectResponse(f"/orgs/{org_id}/projects?message={quote(message)}", status_code=303)


@router.post("/orgs/{org_id}/sources/jira/{site_id}/disconnect")
def jira_site_disconnect(org_id: str, site_id: str, user=Depends(require_org_owner), conn=Depends(get_db)):
    try:
        jira_import.disconnect_site(conn, org_id, site_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="not found") from None
    message = "Disconnected Jira. Imported projects and the issues already read are kept."
    return RedirectResponse(f"/orgs/{org_id}/sources?message={quote(message)}", status_code=303)
