"""The Sources page: what's connected, how fresh it is, connecting Salesforce and Smartsheet, syncing
and restarting imports, and who can read a message. Split out of daily_focus.py."""

from __future__ import annotations

import logging


from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.calendar_sync.base import CalendarClient
from pmo_agents.calendar_sync.tools import (
    fetch_connections_for_user,
)
from pmo_agents.connectors.tools import create_org_connector, delete_org_level_connector, list_org_connectors
from pmo_agents.connectors.signal_sync import restart_native_import, sync_native_signals
from pmo_agents.connectors.errors import ConnectorError, ConnectorNotFoundError
from pmo_agents.connectors.native_signals import PERSONAL_SIGNAL_TYPES
from pmo_agents.email_sync.base import EmailClient
from pmo_agents.email_sync.tools import fetch_connections_for_user as fetch_email_connections_for_user
from pmo_agents.email_sync.tools import (
    fetch_connection as fetch_email_connection,
    restart_signal_import,
)
from pmo_agents.meeting_agent.tools import is_meeting_analysis_enabled
from pmo_agents import pilot_setup
from pmo_agents.source_access import access_controls, set_message_access
from webapp import queries
from webapp.auth import require_org_access, require_org_owner
from webapp.deps import (
    get_db, get_gmail_client, get_google_calendar_client, get_microsoft_calendar_client, get_outlook_client, get_slack_client,
    get_workspace_accounts,
)
from webapp.templating import templates
from webapp.routes.accounts import account_sources_context

from webapp.today_context import (
    sources_context,
)

router = APIRouter()
log = logging.getLogger(__name__)


@router.get("/orgs/{org_id}/sources/slack")
def slack_sources_view(org_id: str, request: Request, message: str | None = None, error: str | None = None,
                       user=Depends(require_org_owner), conn=Depends(get_db),
                       slack_client=Depends(get_slack_client)):
    from pmo_agents import slack_sources
    from pmo_agents.connectors.tools import list_org_connectors
    # A dedicated management visit refreshes metadata; Today and Sources use the worker's cache.
    result = slack_sources.refresh(conn, org_id, slack_client)
    if result.get("errors"):
        error = error or "Couldn't check Slack's channel list. Your previous choices are kept. Try again or reconnect Slack."
    sources = sources_context(conn, org_id, user)
    spaces = slack_sources.workspaces(list_org_connectors(conn, org_id, category="signal"))
    workspace_links = [{"id": str(c["id"]), "name": (c.get("credentials") or {}).get("team_name") or "Slack workspace"}
                       for c in spaces.values()]
    return templates.TemplateResponse(request, "slack_sources.html", {
        "org_id": org_id, "active_nav": "sources", **sources, "workspaces": workspace_links,
        "message": message, "error": error,
    })


@router.post("/orgs/{org_id}/sources/slack/acknowledge")
def acknowledge_slack_channels(org_id: str, channel_keys: list[str] = Form(default=[]), back: str = Form("sources"),
                               user=Depends(require_org_owner), conn=Depends(get_db)):
    from pmo_agents.slack_sources import acknowledge
    acknowledge(conn, org_id, channel_keys)
    destination = {"today": "today", "slack": "sources/slack"}.get(back, "sources")
    return RedirectResponse(url=f"/orgs/{org_id}/{destination}", status_code=303)

@router.post("/orgs/{org_id}/sources/personal/{kind}/{connection_id}/read-here")
def read_personal_source_here(org_id: str, kind: str, connection_id: str,
                              user=Depends(require_org_access), conn=Depends(get_db)):
    """For someone in several organizations: read this one of their own mail or calendar connections into this
    organization from now on (pmo_agents/personal_source_orgs.py). Only the connection's owner can choose."""
    from pmo_agents import personal_source_orgs
    if kind not in personal_source_orgs.TABLES:
        raise HTTPException(status_code=404, detail="connection not found")
    try:
        personal_source_orgs.choose(conn, kind, connection_id, str(user["id"]), org_id)
    except (PermissionError, ValueError):
        raise HTTPException(status_code=404, detail="connection not found") from None
    what = "mail" if kind == "email" else "calendar"
    message = quote(f"Your {what} will be read into this organization from the next scheduled check.")
    return RedirectResponse(url=f"/orgs/{org_id}/sources?message={message}", status_code=303)


@router.get("/orgs/{org_id}/sources/salesforce/connect")
def salesforce_connect_view(
    org_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Tracer-bullet setup for one read-only Salesforce Opportunity source."""
    return templates.TemplateResponse(
        request,
        "salesforce_connect.html",
        {"org_id": org_id, "active_nav": "sources", "error": error},
    )


@router.post("/orgs/{org_id}/sources/salesforce/connect")
def salesforce_connect_submit(
    org_id: str,
    instance_url: str = Form(...),
    api_version: str = Form("v60.0"),
    access_token: str = Form(...),
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    """Validate a provisioned read token by completing the first bounded Opportunity read."""
    back = f"/orgs/{org_id}/sources/salesforce/connect"
    token = access_token.strip()
    if not token:
        return RedirectResponse(
            url=f"{back}?error={quote('A Salesforce read token is required.')}",
            status_code=303,
        )
    try:
        with conn.transaction():
            connector_id = create_org_connector(
                conn,
                org_id,
                None,
                "salesforce_signal",
                "signal",
                config={
                    "owner_user_id": str(user["id"]),
                    "instance_url": instance_url.strip(),
                    "api_version": api_version.strip(),
                },
                credentials={"access_token": token},
                display_name="Salesforce",
            )
            result = sync_native_signals(
                conn,
                org_id,
                connector_id,
                actor_user_id=str(user["id"]),
            )
    except (ConnectorError, ValueError):
        return RedirectResponse(
            url=f"{back}?error={quote('Could not read Salesforce. Check the My Domain, API version and read token.')}",
            status_code=303,
        )
    if result["sync_complete"]:
        count = int(result.get("messages_created") or 0)
        message = (
            f"Connected Salesforce and read {count} new Opportunity signal{'s' if count != 1 else ''}. "
            "Organize the new evidence when you're ready."
            if count
            else "Connected Salesforce. No new Opportunities were found on the first read."
        )
        return RedirectResponse(
            url=f"/orgs/{org_id}/sources?message={quote(message)}#organize-signals",
            status_code=303,
        )
    return RedirectResponse(url=f"/orgs/{org_id}/sources", status_code=303)


@router.get("/orgs/{org_id}/sources/smartsheet/connect")
def smartsheet_connect_view(
    org_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Tiny tracer-bullet setup surface: one sheet + one read token, no write scopes."""
    return templates.TemplateResponse(
        request,
        "smartsheet_connect.html",
        {"org_id": org_id, "active_nav": "sources", "error": error},
    )


@router.post("/orgs/{org_id}/sources/smartsheet/connect")
def smartsheet_connect_submit(
    org_id: str,
    sheet_id: str = Form(...),
    access_token: str = Form(...),
    region: str = Form("us"),
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    """Validate by completing the first bounded read before the connection is committed.

    The token is encrypted by create_org_connector. Evidence remains personal to the connecting
    member until a source-native ACL adapter proves a wider audience.
    """
    back = f"/orgs/{org_id}/sources/smartsheet/connect"
    token = access_token.strip()
    if not token:
        return RedirectResponse(url=f"{back}?error={quote('A Smartsheet read token is required.')}", status_code=303)
    try:
        with conn.transaction():
            connector_id = create_org_connector(
                conn,
                org_id,
                None,
                "smartsheet_signal",
                "signal",
                config={
                    "owner_user_id": str(user["id"]),
                    "sheet_id": sheet_id.strip(),
                    "region": region.strip().casefold() or "us",
                },
                credentials={"access_token": token},
                display_name="Smartsheet",
            )
            result = sync_native_signals(
                conn,
                org_id,
                connector_id,
                actor_user_id=str(user["id"]),
            )
    except (ConnectorError, ValueError) as exc:
        # Do not surface provider response bodies or credentials. The transaction rolls the
        # half-created connector back if validation/read fails.
        log.warning("smartsheet connect failed", exc_info=exc)
        return RedirectResponse(
            url=f"{back}?error={quote('Could not read that Smartsheet sheet. Check the sheet ID, region and read token.')}",
            status_code=303,
        )
    if result["sync_complete"]:
        count = int(result.get("messages_created") or 0)
        message = (
            f"Connected Smartsheet and read {count} new signal{'s' if count != 1 else ''}. "
            "Organize the new evidence when you're ready."
            if count
            else "Connected Smartsheet. No new rows were found on the first read."
        )
        return RedirectResponse(
            url=f"/orgs/{org_id}/sources?message={quote(message)}#organize-signals",
            status_code=303,
        )
    return RedirectResponse(url=f"/orgs/{org_id}/sources", status_code=303)


@router.post("/orgs/{org_id}/sources/connectors/{connector_id}/disconnect-personal")
def disconnect_personal_signal_view(
    org_id: str, connector_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    row = next(
        (
            item for item in list_org_connectors(conn, org_id, category="signal")
            if str(item["id"]) == connector_id
        ),
        None,
    )
    if (
        row is None
        or str((row.get("config") or {}).get("owner_user_id")) != str(user["id"])
        or row.get("connector_type") not in PERSONAL_SIGNAL_TYPES
    ):
        raise HTTPException(status_code=404, detail="Source not found")
    delete_org_level_connector(conn, org_id, connector_id)
    return RedirectResponse(url=f"/orgs/{org_id}/sources", status_code=303)


@router.get("/orgs/{org_id}/sources")
def sources_view(
    org_id: str, request: Request, error: str | None = None, message: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db),
    accounts=Depends(get_workspace_accounts),
):
    """Where the org's work signals come from: each source as a card with its state and the one
    thing to do next (connect, sync, or finish setup), plus pasting a single signal by hand.
    Syncing and pasting still return to Today, where anything they turn up appears."""
    sources = sources_context(conn, org_id, user)
    account_status = account_sources_context(conn, str(user["id"]), accounts)
    # Count the same bundles the page shows, including a documents-only account.
    sources["connected_count"] += (sum(bool(a["connected"]) for a in account_status)
                                  - len(sources["email_connections"]) - len(sources["calendar_connections"]))
    return templates.TemplateResponse(
        request, "sources.html",
        {
            "org_id": org_id, "active_nav": "sources", "error": error, "message": message,
            **sources,
            "accounts": account_status,
            **access_controls(conn, org_id, str(user["id"])),
            "meeting_analysis_enabled": is_meeting_analysis_enabled(conn, org_id),
            "optimization_suggestions": queries.compute_optimization_suggestions(conn, org_id),
            "pilot_sources": [pilot_setup.SOURCES[k].label for k in (pilot_setup.chosen_sources(conn, org_id) or [])],
            # Only the pilot's chosen sources are offered to connect; None offers every source.
            "pilot_keys": pilot_setup.chosen_sources(conn, org_id),
            # Who has connected what names people, so only those who run the organization see it.
            "coverage": pilot_setup.coverage(conn, org_id)
            if request.state.org_membership["is_owner"] or request.state.org_membership["is_admin"] else None,
        },
    )


@router.post('/orgs/{org_id}/sources/connectors/{connector_id}/sync')
def sync_personal_native_signal_view(
    org_id: str, connector_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Manual refresh for a personal native source.

    This reuses the exact bounded connector sync used by the worker. Ownership is rechecked under
    the connector lock before credentials are decrypted, so posting another member's connector id
    cannot read their source.
    """
    try:
        result = sync_native_signals(
            conn, org_id, connector_id, actor_user_id=str(user['id'])
        )
    except ConnectorNotFoundError as exc:
        raise HTTPException(status_code=404, detail='Source not found') from exc
    except Exception:
        error = quote('Could not sync this source right now. Try again later.')
        return RedirectResponse(url=f'/orgs/{org_id}/sources?error={error}', status_code=303)
    if result.get('status') == 'pilot_source_paused':
        error = quote("This source isn't chosen for this pilot. Ask your organization's Owner to change the sources.")
        return RedirectResponse(url=f'/orgs/{org_id}/sources?error={error}', status_code=303)
    if result['sync_complete']:
        count = int(result.get('messages_created') or 0)
        message = (
            f"Read {count} new source signal{'s' if count != 1 else ''}. Organize the new evidence when you're ready."
            if count else "This source is up to date; no new signals were found."
        )
        return RedirectResponse(
            url=f"/orgs/{org_id}/sources?message={quote(message)}#organize-signals",
            status_code=303,
        )
    return RedirectResponse(url=f'/orgs/{org_id}/sources', status_code=303)


@router.post('/orgs/{org_id}/sources/connectors/{connector_id}/restart')
def restart_native_signal_view(org_id: str, connector_id: str,
                               user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        restart_native_import(conn, org_id, connector_id, actor_user_id=str(user['id']))
    except ConnectorNotFoundError as exc:
        raise HTTPException(status_code=404, detail='Source not found') from exc
    except (ConnectorError, ValueError) as exc:
        raise HTTPException(status_code=400, detail='Source import could not be restarted') from exc
    return RedirectResponse(url=f'/orgs/{org_id}/sources', status_code=303)


@router.post('/orgs/{org_id}/sources/connectors/{connector_id}/continue')
def continue_native_signal_view(org_id: str, connector_id: str,
                                user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        result = sync_native_signals(conn, org_id, connector_id, actor_user_id=str(user['id']), require_pending=True)
    except ConnectorNotFoundError as exc:
        raise HTTPException(status_code=404, detail='Source not found') from exc
    except Exception:
        # Provider URLs, cursor tokens, responses and credentials never enter a redirect or page.
        error = quote('Could not continue this import. Try again or restart it.')
        return RedirectResponse(url=f'/orgs/{org_id}/sources?error={error}', status_code=303)
    if result.get('status') == 'pilot_source_paused':
        error = quote("This source isn't chosen for this pilot. Ask your organization's Owner to change the sources.")
        return RedirectResponse(url=f'/orgs/{org_id}/sources?error={error}', status_code=303)
    destination = 'today' if result['sync_complete'] else 'sources'
    return RedirectResponse(url=f'/orgs/{org_id}/{destination}', status_code=303)


@router.post("/orgs/{org_id}/sources/messages/{message_id}/access")
def update_source_access(org_id: str, message_id: str, mode: str = Form(...),
                         reader_user_ids: list[str] = Form([]),
                         user=Depends(require_org_access), conn=Depends(get_db)):
    import uuid
    try:
        message_id = str(uuid.UUID(message_id))
        set_message_access(conn, org_id, message_id, actor_user_id=str(user["id"]),
                           mode=mode, reader_user_ids=reader_user_ids)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="Source access could not be changed") from exc
    return RedirectResponse(url=f"/orgs/{org_id}/sources", status_code=303)


@router.post("/orgs/{org_id}/calendar/{connection_id}/sync-signal")
def sync_calendar_signal_view(
    org_id: str, connection_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
    google_calendar_client: CalendarClient = Depends(get_google_calendar_client),
    microsoft_calendar_client: CalendarClient = Depends(get_microsoft_calendar_client),
):
    """Pulls the CURRENT user's real meetings into THIS org's suggestions inbox -- the OAuth
    connection itself is account-wide (connect once via /calendar), but pulling into a specific
    org's suggestions is deliberately triggered per-org, since a user can belong to more than one
    org and there's no single "right" org to attribute a personal calendar's meetings to."""
    connection = next(
        (c for c in fetch_connections_for_user(conn, user["id"]) if str(c["id"]) == connection_id), None,
    )
    if connection is None:
        raise HTTPException(status_code=404, detail="calendar connection not found")

    calendar_client = google_calendar_client if connection["provider"] == "google" else microsoft_calendar_client
    return _sync_now(conn, "calendar", org_id, user, connection, calendar_client)


@router.post("/orgs/{org_id}/email/{connection_id}/sync-signal")
def sync_email_signal_view(
    org_id: str, connection_id: str,
    user=Depends(require_org_access), conn=Depends(get_db),
    gmail_client: EmailClient = Depends(get_gmail_client),
    outlook_client: EmailClient = Depends(get_outlook_client),
):
    """Mirrors sync_calendar_signal_view exactly -- the OAuth connection itself is account-wide
    (connect once via /email), but pulling into a specific org's suggestions is per-org."""
    connection = next(
        (c for c in fetch_email_connections_for_user(conn, user["id"]) if str(c["id"]) == connection_id), None,
    )
    if connection is None:
        raise HTTPException(status_code=404, detail="email connection not found")

    email_client = gmail_client if connection["provider"] == "google" else outlook_client
    return _sync_now(conn, "email", org_id, user, connection, email_client)


_SYNC_STOPPED = {
    "pilot_source_paused": "This source is paused or isn't chosen for this pilot.",
    "membership_removed": "You no longer belong to this organization.",
    "reauth_required": "Your {what} sign-in has expired. Connect it again from Sources.",
}


def _sync_now(conn, kind: str, org_id: str, user: dict, connection: dict, client) -> RedirectResponse:
    """Sync now: the same steps as the worker's scheduled pull (personal_pull)."""
    from pmo_agents import personal_pull
    try:
        result = personal_pull.pull_now(conn, kind, org_id, str(user["id"]), str(connection["id"]),
                                        connection["provider"], client)
    except Exception as exc:
        log.warning("sync now (%s) failed", kind, exc_info=exc)  # provider detail stays in the log, not the URL
        message = quote(f"Could not sync your {kind} right now. Try again in a moment.")
        return RedirectResponse(url=f"/orgs/{org_id}/today?error={message}", status_code=303)
    if result.get("status") == "pilot_source_paused":
        raise HTTPException(status_code=403, detail=_SYNC_STOPPED["pilot_source_paused"])
    stopped = _SYNC_STOPPED.get(result.get("status"))
    if stopped:
        return RedirectResponse(url=f"/orgs/{org_id}/sources?error={quote(stopped.format(what=kind))}", status_code=303)
    destination = "today" if result.get("sync_complete", True) else "sources"
    return RedirectResponse(url=f"/orgs/{org_id}/{destination}", status_code=303)


@router.post('/orgs/{org_id}/email/{connection_id}/restart-signal')
def restart_email_signal_view(org_id: str, connection_id: str,
                              user=Depends(require_org_access), conn=Depends(get_db)):
    if fetch_email_connection(conn, user['id'], connection_id) is None:
        raise HTTPException(status_code=404, detail='email connection not found')
    restart_signal_import(conn, org_id, user['id'], connection_id)
    return RedirectResponse(url=f'/orgs/{org_id}/sources', status_code=303)

