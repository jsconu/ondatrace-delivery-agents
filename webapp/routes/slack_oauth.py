"""Real Slack OAuth v2 "Add to Slack" flow (Phase 50) -- the first user-facing "redirect out, come
back with a code" flow in this app, and the first place needing a real CSRF `state` parameter (no
prior pattern to copy -- see oauth_states table, Context in the plan file).

Slack's bot-token install is workspace-wide, not channel-scoped, so channel selection can't happen
during the OAuth redirect itself -- the callback creates the org_connectors row immediately but
enabled=False, then redirects to a "choose a channel" step that finishes setup. A connector stuck
mid-setup can't be synced/sent through, via the existing ConnectorDisabledError fail-closed gate
built in Phase 8 -- zero new guard logic needed for that.

The callback route itself is deliberately NOT org/project-scoped -- Slack's app dashboard only
accepts one static redirect URI, so org/project/user identity is recovered from the oauth_states
row (looked up by the state token), never from the URL path.
"""

from __future__ import annotations

import logging

from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents.connectors.errors import SlackApiError
from pmo_agents.connectors.slack_client import SlackClient
from pmo_agents.connectors.tools import create_org_connector, fetch_connector_row, set_connector_config_and_enable
from webapp import oauth_state
from webapp import queries
from webapp.auth import get_current_user, require_org_access, require_org_owner
from webapp.deps import get_db, get_slack_client, public_base_url
from webapp.templating import templates

router = APIRouter()
log = logging.getLogger(__name__)


def _base_url(request: Request) -> str:
    return public_base_url(request)


_SLACK_NOT_SET_UP = quote(
    "Slack isn't set up on this Ondatrace site yet, so it can't be connected. "
    "Your Ondatrace administrator needs to add it first."
)


def _slack_redirect_uri(request: Request) -> str:
    return f"{_base_url(request)}/oauth/slack/callback"


@router.get("/orgs/{org_id}/projects/{project_id}/connectors/slack/connect")
def slack_connect(
    org_id: str, project_id: str, request: Request,
    user=Depends(require_org_access), conn=Depends(get_db), slack_client: SlackClient = Depends(get_slack_client),
):
    project = queries.fetch_project(conn, org_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="project not found")
    if not slack_client.configured:
        return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/connectors?error={_SLACK_NOT_SET_UP}", status_code=303)

    state = oauth_state.issue(conn, "slack", str(user["id"]), org_id=org_id, project_id=project_id)

    authorize_url = slack_client.build_authorize_url(state, _slack_redirect_uri(request))
    return RedirectResponse(url=authorize_url, status_code=303)


@router.get("/orgs/{org_id}/connectors/slack/connect-signal")
def slack_connect_signal(
    org_id: str, request: Request,
    user=Depends(require_org_owner), conn=Depends(get_db), slack_client: SlackClient = Depends(get_slack_client),
):
    """Org-level counterpart of slack_connect (Phase 51) -- initiates a connector for the new
    'signal' category (project_id NULL), dedicated to feeding Project Signal Agent's org-level
    inbox_messages rather than one project's own comms_log."""
    if not slack_client.configured:
        return RedirectResponse(url=f"/orgs/{org_id}/sources?error={_SLACK_NOT_SET_UP}", status_code=303)
    state = oauth_state.issue(conn, "slack", str(user["id"]), org_id=org_id)

    authorize_url = slack_client.build_authorize_url(state, _slack_redirect_uri(request))
    return RedirectResponse(url=authorize_url, status_code=303)


@router.get("/oauth/slack/callback")
def slack_callback(
    request: Request, code: str | None = None, state: str | None = None, error: str | None = None,
    user=Depends(get_current_user), conn=Depends(get_db), slack_client: SlackClient = Depends(get_slack_client),
):
    # Atomic consume-on-read: a replayed/reused state token returns no row the second time, no
    # separate used_at flag needed.
    grant = oauth_state.consume(conn, state, "slack", str(user["id"]))

    org_id = str(grant.org_id)
    is_signal = grant.project_id is None
    project_id = None if is_signal else str(grant.project_id)
    connectors_url = f"/orgs/{org_id}/getting-started" if is_signal else f"/orgs/{org_id}/projects/{project_id}/connectors"

    if error or not code:
        message = quote(f"Slack connection was not completed ({error or 'no code returned'}).")
        return RedirectResponse(url=f"{connectors_url}?error={message}", status_code=303)

    try:
        token_data = slack_client.exchange_code_for_token(code, _slack_redirect_uri(request))
    except Exception as exc:
        # Mirrors run_scan_view/generate_update_view's own external-API failure handling -- a
        # real Slack rejection (expired/reused code, misconfigured client secret) must never
        # surface as a raw 500, only as a friendly redirect back to the recovered project.
        log.warning("slack_oauth failed", exc_info=exc)  # provider detail stays in the log, not the URL
        message = quote(f"Could not complete the Slack connection. Try again in a moment.")
        return RedirectResponse(url=f"{connectors_url}?error={message}", status_code=303)

    team = token_data.get("team", {})
    connector_type = "slack_signal" if is_signal else "slack_comms"
    category = "signal" if is_signal else "comms"
    org_connector_id = create_org_connector(
        conn, org_id, project_id, connector_type, category,
        config={},
        credentials={
            "bot_token": token_data.get("access_token"),
            "team_id": team.get("id"),
            "team_name": team.get("name"),
            "bot_user_id": token_data.get("bot_user_id"),
        },
        enabled=False,
        display_name=f"Slack – {team.get('name', 'unknown workspace')}",
    )
    if is_signal:
        return RedirectResponse(
            url=f"/orgs/{org_id}/connectors/{org_connector_id}/slack/choose-channel", status_code=303,
        )
    return RedirectResponse(
        url=f"/orgs/{org_id}/projects/{project_id}/connectors/{org_connector_id}/slack/choose-channel",
        status_code=303,
    )


@router.get("/orgs/{org_id}/projects/{project_id}/connectors/{org_connector_id}/slack/choose-channel")
def slack_choose_channel_form(
    org_id: str, project_id: str, org_connector_id: str, request: Request, error: str | None = None,
    user=Depends(require_org_access), conn=Depends(get_db), slack_client: SlackClient = Depends(get_slack_client),
):
    connector = fetch_connector_row(conn, org_id, org_connector_id)
    if connector is None or str(connector["project_id"]) != project_id or connector["connector_type"] != "slack_comms":
        raise HTTPException(status_code=404, detail="Slack connector not found for this project")

    channels, problem = _channels(slack_client, connector)
    error = error or problem
    return templates.TemplateResponse(
        request, "slack_choose_channel.html",
        {"org_id": org_id, "project_id": project_id, "org_connector_id": org_connector_id,
         "channels": channels, "error": error},
    )


@router.post("/orgs/{org_id}/projects/{project_id}/connectors/{org_connector_id}/slack/choose-channel")
def slack_choose_channel_submit(
    org_id: str, project_id: str, org_connector_id: str, channel_id: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db), slack_client: SlackClient = Depends(get_slack_client),
):
    connector = fetch_connector_row(conn, org_id, org_connector_id)
    if connector is None or str(connector["project_id"]) != project_id or connector["connector_type"] != "slack_comms":
        raise HTTPException(status_code=404, detail="Slack connector not found for this project")

    if not channel_id:
        message = quote("Choose a channel to finish connecting Slack.")
        return RedirectResponse(
            url=f"/orgs/{org_id}/projects/{project_id}/connectors/{org_connector_id}/slack/choose-channel?error={message}",
            status_code=303,
        )

    # channel_name is resolved server-side from the bot's own channel list, never trusted from the
    # submitted form -- a radio button only carries channel_id, and a stray/tampered channel_name
    # field would otherwise drift from what the picker actually presented.
    channels, _problem = _channels(slack_client, connector)
    channel_name = next((c["name"] for c in channels if c["id"] == channel_id), "")

    set_connector_config_and_enable(conn, org_connector_id, {"channel_id": channel_id, "channel_name": channel_name})
    return RedirectResponse(url=f"/orgs/{org_id}/projects/{project_id}/connectors", status_code=303)


def _channels(slack_client: SlackClient, connector: dict, include_private: bool = False) -> tuple[list[dict], str | None]:
    """The channels to choose from, or a readable reason when Slack refuses (e.g. a missing scope).
    Private channels only for the organization-wide source: its messages can be restricted to the
    channel's members (inbox_messages.access_mode); project comms can't, so they stay public-only."""
    try:
        return slack_client.list_channels(connector["credentials"]["bot_token"], include_private=include_private), None
    except SlackApiError as exc:
        log.warning("Slack channel list refused: %s", exc)
        return [], ("Slack wouldn't list this workspace's channels. Reconnect Slack, and if it keeps "
                    "happening, check the app's bot scopes include channels:read.")


def _connected_channels(conn, org_id: str, team_id: str | None) -> dict[str, str]:
    """Channel id -> connector id for this workspace's channels the organization already reads."""
    from pmo_agents.encryption import decrypt_credentials_dict
    rows = conn.execute(
        "SELECT id, config, credentials FROM org_connectors "
        "WHERE org_id = %s AND connector_type = 'slack_signal' AND enabled", (org_id,),
    ).fetchall()
    out = {}
    for r in rows:
        channel = (r["config"] or {}).get("channel_id")
        team = decrypt_credentials_dict(r["credentials"] or {}).get("team_id")
        if channel and (team_id is None or team in (None, team_id)):
            out[channel] = str(r["id"])
    return out


@router.get("/orgs/{org_id}/connectors/{org_connector_id}/slack/choose-channel")
def slack_choose_channel_signal_form(
    org_id: str, org_connector_id: str, request: Request, error: str | None = None, message: str | None = None,
    user=Depends(require_org_owner), conn=Depends(get_db), slack_client: SlackClient = Depends(get_slack_client),
):
    """Org-level counterpart of slack_choose_channel_form -- no /projects/{project_id}/ path
    segment, so no collision with the project-scoped route above. Several channels can be chosen;
    each becomes its own connector sharing this workspace's sign-in (see the submit below)."""
    connector = fetch_connector_row(conn, org_id, org_connector_id)
    if connector is None or connector["project_id"] is not None or connector["connector_type"] != "slack_signal":
        raise HTTPException(status_code=404, detail="Slack signal connector not found for this org")

    channels, problem = _channels(slack_client, connector, include_private=True)
    if problem is None:
        from pmo_agents.slack_sources import record_channels
        record_channels(conn, org_id, connector, channels)
    error = error or problem
    return templates.TemplateResponse(
        request, "slack_choose_channel.html",
        {"org_id": org_id, "org_connector_id": org_connector_id, "channels": channels,
         "connected": _connected_channels(conn, org_id, connector["credentials"].get("team_id")),
         "error": error, "message": message, "signal_mode": True},
    )


@router.post("/orgs/{org_id}/connectors/{org_connector_id}/slack/choose-channel")
def slack_choose_channel_signal_submit(
    org_id: str, org_connector_id: str, channel_id: list[str] = Form(default=[]),
    user=Depends(require_org_owner), conn=Depends(get_db), slack_client: SlackClient = Depends(get_slack_client),
):
    """Connect every chosen channel. The first fills this connector if its setup isn't finished;
    each other one gets a connector of its own with the same workspace sign-in, so each channel
    keeps its own sync, live events and, for a private channel, its own members-only readers."""
    connector = fetch_connector_row(conn, org_id, org_connector_id)
    if connector is None or connector["project_id"] is not None or connector["connector_type"] != "slack_signal":
        raise HTTPException(status_code=404, detail="Slack signal connector not found for this org")
    picker = f"/orgs/{org_id}/connectors/{org_connector_id}/slack/choose-channel"

    connected = _connected_channels(conn, org_id, connector["credentials"].get("team_id"))
    wanted = [c for c in dict.fromkeys(channel_id) if c and c not in connected]
    if not wanted:
        return RedirectResponse(url=f"{picker}?error={quote('Choose at least one channel to connect.')}",
                                status_code=303)

    channels, _problem = _channels(slack_client, connector, include_private=True)
    by_id = {c["id"]: c for c in channels}
    from pmo_agents.connectors.slack_private import refresh_members
    reuse_this_one = not connector["enabled"]
    added, refused = [], []
    for cid in wanted:
        chosen = by_id.get(cid)
        if chosen is None:
            refused.append(f"a channel that isn't available any more ({cid})")
            continue
        target = org_connector_id if reuse_this_one else create_org_connector(
            conn, org_id, None, "slack_signal", "signal", config={},
            credentials=connector["credentials"], enabled=False, display_name=connector.get("display_name"),
        )
        config = {"channel_id": cid, "channel_name": chosen["name"], "is_private": bool(chosen.get("is_private"))}
        if config["is_private"] and refresh_members(
                conn, org_id, target, slack_client, connector["credentials"]["bot_token"], cid) is None:
            refused.append(chosen["name"])
            if target != org_connector_id:
                conn.execute("DELETE FROM org_connectors WHERE org_id = %s AND id = %s", (org_id, target))
            continue
        set_connector_config_and_enable(conn, target, config)
        if target == org_connector_id:
            reuse_this_one = False
        added.append(chosen["name"])

    if refused:
        note = (f"Connected: {', '.join('#' + n for n in added)}. " if added else "")
        error = (note + "Couldn't connect " + ", ".join(refused) + ". A private channel needs Ondatrace to "
                 "read its members: reconnect Slack to grant the new permissions, then try again.")
        return RedirectResponse(url=f"{picker}?error={quote(error)}", status_code=303)
    return RedirectResponse(url=f"/orgs/{org_id}/getting-started", status_code=303)

