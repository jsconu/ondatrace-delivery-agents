"""Self-service Salesforce OAuth for the personal read-only Opportunity signal source."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.salesforce_oauth import SalesforceOAuthClient
from pmo_agents.connectors.signal_sync import sync_native_signals
from pmo_agents.connectors.tools import create_org_connector, fetch_connector_row, set_connector_config_and_enable
from webapp import oauth_state
from webapp.auth import get_current_user, require_org_access
from webapp.deps import get_db, get_salesforce_oauth_client, public_base_url
from webapp.templating import templates

router = APIRouter()


def _base_url(request: Request) -> str:
    return public_base_url(request)


def _redirect_uri(request: Request) -> str:
    return f"{_base_url(request)}/oauth/salesforce/callback"


@router.get("/orgs/{org_id}/sources/salesforce/oauth")
def salesforce_oauth_start(
    org_id: str,
    request: Request,
    user=Depends(require_org_access),
    conn=Depends(get_db),
    oauth_client: SalesforceOAuthClient = Depends(get_salesforce_oauth_client),
):
    if not oauth_client.configured:
        message = quote(
            "Salesforce browser sign-in is not configured on this Ondatrace site yet. "
            "A provisioned read token can still be used below."
        )
        return RedirectResponse(
            url=f"/orgs/{org_id}/sources/salesforce/connect?error={message}",
            status_code=303,
        )
    state = oauth_state.issue(conn, "salesforce_signal", str(user["id"]), org_id=org_id)
    return RedirectResponse(
        url=oauth_client.build_authorize_url(state, _redirect_uri(request)),
        status_code=303,
    )


@router.get("/oauth/salesforce/callback")
def salesforce_oauth_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    user=Depends(get_current_user),
    conn=Depends(get_db),
    oauth_client: SalesforceOAuthClient = Depends(get_salesforce_oauth_client),
):
    grant = oauth_state.consume(conn, state, "salesforce_signal", str(user["id"]))

    org_id = str(grant.org_id)
    back = f"/orgs/{org_id}/sources"
    if error or not code:
        message = quote(f"Salesforce connection was not completed ({error or 'no code returned'}).")
        return RedirectResponse(url=f"{back}?error={message}", status_code=303)

    try:
        token_data = oauth_client.exchange_code_for_token(code, _redirect_uri(request))
        access_token = str(token_data.get("access_token") or "").strip()
        refresh_token = str(token_data.get("refresh_token") or "").strip()
        instance_url = str(token_data.get("instance_url") or "").strip()
        if not access_token or not refresh_token or not instance_url:
            raise ConnectorError(
                "Salesforce did not return durable read authorization; reconnect with offline access"
            )
        connector_id = create_org_connector(
            conn,
            org_id,
            None,
            "salesforce_signal",
            "signal",
            config={
                "owner_user_id": str(user["id"]),
                "instance_url": instance_url,
                "api_version": "v60.0",
                "auth_mode": "oauth",
            },
            credentials={
                "access_token": access_token,
                "refresh_token": refresh_token,
            },
            display_name="Salesforce",
            enabled=False,  # read nothing, even in the background, until accounts are chosen
        )
    except (ConnectorError, ValueError):
        message = quote(
            "Could not complete the Salesforce connection. Confirm that the Ondatrace app has "
            "API and offline-access permission, then try again."
        )
        return RedirectResponse(url=f"{back}?error={message}", status_code=303)
    # Nothing is read until the accounts are chosen (pilot spec: the shared scope).
    return RedirectResponse(url=f"/orgs/{org_id}/sources/salesforce/{connector_id}/accounts", status_code=303)


def _own_salesforce(conn, org_id: str, connector_id: str, user: dict) -> dict:
    row = fetch_connector_row(conn, org_id, connector_id)
    if (row is None or row["connector_type"] != "salesforce_signal"
            or str((row["config"] or {}).get("owner_user_id")) != str(user["id"])):
        raise HTTPException(status_code=404, detail="Salesforce connection not found")
    return row


def _accounts(conn, org_id: str, row: dict, oauth_client) -> list[dict]:
    from pmo_agents.connectors.native_signals import SalesforceSignalConnector
    from pmo_agents.connectors.read_http import ExpiredSignalAuth
    from pmo_agents.connectors.signal_sync import _renew_salesforce
    try:
        return SalesforceSignalConnector(row["config"], row["credentials"]).list_accounts()
    except ExpiredSignalAuth:
        credentials = _renew_salesforce(conn, org_id, row, oauth_client,
                                        rejected_token=(row["credentials"] or {}).get("access_token"))
        return SalesforceSignalConnector(row["config"], credentials).list_accounts()


@router.get("/orgs/{org_id}/sources/salesforce/{connector_id}/accounts")
def salesforce_accounts_view(
    org_id: str, connector_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db),
    oauth_client: SalesforceOAuthClient = Depends(get_salesforce_oauth_client),
):
    row = _own_salesforce(conn, org_id, connector_id, user)
    try:
        accounts, error = _accounts(conn, org_id, row, oauth_client), None
    except (ConnectorError, ValueError):
        accounts, error = [], "Salesforce didn't list your accounts. Try again, or connect Salesforce again."
    return templates.TemplateResponse(request, "salesforce_accounts.html", {
        "org_id": org_id, "active_nav": "sources", "connector_id": connector_id, "accounts": accounts,
        "chosen": (row["config"] or {}).get("account_ids") or [],
        "error": error or request.query_params.get("error")})


@router.post("/orgs/{org_id}/sources/salesforce/{connector_id}/accounts")
def salesforce_accounts_save(
    org_id: str, connector_id: str, account_ids: list[str] = Form([]),
    user=Depends(require_org_access), conn=Depends(get_db),
    oauth_client: SalesforceOAuthClient = Depends(get_salesforce_oauth_client),
):
    from pmo_agents.connectors.native_signals import _SF_ID
    row = _own_salesforce(conn, org_id, connector_id, user)
    chosen = [a for a in dict.fromkeys(account_ids) if _SF_ID.fullmatch(a)]
    back = f"/orgs/{org_id}/sources"
    if not chosen:
        message = quote("Tick at least one account.")
        return RedirectResponse(url=f"/orgs/{org_id}/sources/salesforce/{connector_id}/accounts?error={message}",
                                status_code=303)
    set_connector_config_and_enable(conn, connector_id, {**(row["config"] or {}), "account_ids": chosen})
    try:
        result = sync_native_signals(conn, org_id, connector_id, actor_user_id=str(user["id"]),
                                     salesforce_oauth_client=oauth_client)
    except (ConnectorError, ValueError):
        message = quote("Saved your accounts, but the first read didn't finish. It will run again on its own.")
        return RedirectResponse(url=f"{back}?error={message}", status_code=303)
    count = int(result.get("messages_created") or 0)
    message = (f"Connected Salesforce for {len(chosen)} account{'s' if len(chosen) != 1 else ''} and read "
               f"{count} opportunit{'ies' if count != 1 else 'y'}.")
    return RedirectResponse(url=f"{back}?message={quote(message)}#organize-signals", status_code=303)
