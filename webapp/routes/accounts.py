"""Personal account sign-in and mail choices, managed from the combined Sources page."""

from __future__ import annotations

from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

import httpx

from pmo_agents import workspace_accounts
from pmo_agents.email_sync import tools as email_tools
from pmo_agents.email_sync.errors import EmailAuthError
from webapp import oauth_state
from webapp.auth import get_current_user
from webapp.deps import get_db, get_gmail_client, get_workspace_accounts, public_base_url
from webapp.templating import templates

router = APIRouter()
PAGE = "/account/connections"


def _redirect_uri(request: Request, provider: str) -> str:
    base = public_base_url(request)
    return f"{base}/oauth/account/{provider}/callback"


def account_sources_context(conn, user_id: str, accounts) -> list[dict]:
    """Only the viewing person's account status and mail choices; never other members'."""
    status = workspace_accounts.account_status(conn, user_id)
    for account in status:
        account["available"] = accounts.configured(account["key"])
        account["mail"] = email_tools.read_choices(conn, user_id, account["key"])
    return status


@router.get(PAGE)
def accounts_view(
    request: Request, message: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    accounts: workspace_accounts.WorkspaceAccounts = Depends(get_workspace_accounts),
):
    # Keep existing links and OAuth return addresses working, with one destination in the UI.
    org_id = getattr(request.state, "nav_org_id", None)
    if org_id:
        query = urlencode({key: value for key, value in {"message": message, "error": error}.items() if value})
        return RedirectResponse(f"/orgs/{org_id}/sources" + (f"?{query}" if query else ""), status_code=303)
    return templates.TemplateResponse(request, "accounts.html", {
        "accounts": account_sources_context(conn, str(user["id"]), accounts),
        "active_nav": "sources", "message": message, "error": error,
    })


@router.get("/account/connect/{provider}")
def account_connect(
    provider: str, request: Request, user=Depends(get_current_user), conn=Depends(get_db),
    accounts: workspace_accounts.WorkspaceAccounts = Depends(get_workspace_accounts),
):
    if provider not in workspace_accounts.ACCOUNTS:
        raise HTTPException(status_code=404, detail="not found")
    label = workspace_accounts.ACCOUNTS[provider].label
    if not accounts.configured(provider):
        message = f"{label} isn't set up on this Ondatrace site yet. Your Ondatrace administrator needs to add it first."
        return RedirectResponse(f"{PAGE}?error={quote(message)}", status_code=303)
    state = oauth_state.issue(conn, f"account_{provider}", str(user["id"]))
    return RedirectResponse(accounts.build_authorize_url(provider, state, _redirect_uri(request, provider)), status_code=303)


@router.get("/oauth/account/{provider}/callback")
def account_callback(
    provider: str, request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    accounts: workspace_accounts.WorkspaceAccounts = Depends(get_workspace_accounts),
):
    if provider not in workspace_accounts.ACCOUNTS or not state:
        raise HTTPException(status_code=400, detail="missing or unknown sign-in")
    oauth_state.consume(conn, state, f"account_{provider}", str(user["id"]))
    label = workspace_accounts.ACCOUNTS[provider].label
    if error or not code:
        message = f"{label} wasn't connected" + (": the sign-in was cancelled." if error == "access_denied" else ". Try again.")
        return RedirectResponse(f"{PAGE}?error={quote(message)}", status_code=303)
    try:
        tokens = accounts.exchange(provider, code, _redirect_uri(request, provider))
    except workspace_accounts.AccountSignInError as exc:
        return RedirectResponse(f"{PAGE}?error={quote(str(exc))}", status_code=303)
    try:
        email = accounts.account_email(provider, tokens["access_token"])
    except Exception:  # the account still connects; only the address shown is missing
        email = None
    services = workspace_accounts.connect(conn, str(user["id"]), provider, tokens, email)
    message = f"Connected {label}{f' ({email})' if email else ''}: {', '.join(services)}."
    # Then propose what to read, the way Jira's import proposes projects.
    return RedirectResponse(f"/account/connections/{provider}/mail?message={quote(message)}", status_code=303)


def _mail_options(conn, user: dict, provider: str, accounts, gmail_client) -> list[dict]:
    if provider != "google":
        return accounts.list_mail_labels(provider, "")
    connection = next((c for c in email_tools.fetch_connections_for_user(conn, str(user["id"]))
                       if c["provider"] == "google"), None)
    try:
        token = email_tools.get_valid_access_token(conn, connection, gmail_client) if connection else ""
    except (EmailAuthError, httpx.HTTPError):
        token = ""
    if not token:
        return [{"id": i, "name": n, "kind": "tab"} for i, n in workspace_accounts.GMAIL_TABS]
    return accounts.list_mail_labels(provider, token)


@router.get("/account/connections/{provider}/mail")
def mail_choices_view(
    provider: str, request: Request, message: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db),
    accounts: workspace_accounts.WorkspaceAccounts = Depends(get_workspace_accounts),
    gmail_client=Depends(get_gmail_client),
):
    if provider not in workspace_accounts.ACCOUNTS:
        raise HTTPException(status_code=404, detail="not found")
    choices = email_tools.read_choices(conn, str(user["id"]), provider)
    if choices is None:
        return RedirectResponse(PAGE, status_code=303)
    skipped = {e["id"] for e in choices["skip"]}
    options = _mail_options(conn, user, provider, accounts, gmail_client)
    for option in options:
        option["skipped"] = option["id"] in skipped
    return templates.TemplateResponse(request, "account_mail.html", {
        "provider": provider, "label": workspace_accounts.ACCOUNTS[provider].label, "message": message,
        "active_nav": "sources",
        "tabs": [o for o in options if o["kind"] == "tab"], "labels": [o for o in options if o["kind"] == "label"],
        "confirmed": choices["confirmed"],
    })


@router.post("/account/connections/{provider}/mail")
def mail_choices_save(
    provider: str, skip: list[str] = Form(default=[]),
    user=Depends(get_current_user), conn=Depends(get_db),
):
    if provider not in workspace_accounts.ACCOUNTS:
        raise HTTPException(status_code=404, detail="not found")
    if len(skip) > 500:
        raise HTTPException(status_code=400, detail="too many choices")
    entries = []
    for value in skip:
        label_id, _, name = value.partition("|")
        if label_id and len(value) <= 400:
            entries.append({"id": label_id, "name": name or label_id})
    if not email_tools.save_read_choices(conn, str(user["id"]), provider, entries):
        return RedirectResponse(PAGE, status_code=303)
    names = ", ".join(e["name"] for e in entries)
    message = "Ondatrace will read all your mail." if not entries else f"Ondatrace will skip: {names}."
    return RedirectResponse(f"{PAGE}?message={quote(message)}", status_code=303)

