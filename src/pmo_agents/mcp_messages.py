"""Private, reviewed follow-up messages with a committed send claim before external I/O."""
from uuid import UUID
import re
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.mcp_schedule import managed_project
from pmo_agents.connectors.tools import fetch_connector_row
from pmo_agents.connectors.registry import get_connector
from pmo_agents.email_sync import tools as email_tools
from pmo_agents.email_sync.outlook_client import OutlookClient
from pmo_agents.meeting_platforms.base import MESSAGE_LIMITS, PROVIDERS, MeetingPlatformAuthError, MessageRefused

# Transports that send to one person by email address; Slack posts to the project's configured channel.
PERSON_TRANSPORTS = ("outlook", *MESSAGE_LIMITS)


def platform_client(provider):
    """The Zoom or Webex client that sends a person's direct message (a seam for tests)."""
    from pmo_agents.meeting_platforms.webex import WebexClient
    from pmo_agents.meeting_platforms.zoom import ZoomClient
    return {"zoom": ZoomClient, "webex": WebexClient}[provider]()


def _platform_send(provider, token, destination, body):
    client = platform_client(provider)
    send = client.send_chat_message if provider == "zoom" else client.send_message
    return send(token, destination, body)

def item(conn, org, member, finding):
    row = AttentionView.for_member(conn, org, member).item("finding", str(UUID(finding)))
    if not row:
        raise PermissionError("Refresh Today to check your access to this finding.")
    return row

def choices(conn, org, member, finding):
    detail = item(conn, org, member, finding)
    options = []
    for row in conn.execute("SELECT id,provider_account_email FROM user_email_connections WHERE user_id=%s AND provider='microsoft'", (member,)).fetchall():
        options.append(dict(id=str(row["id"]), transport="outlook", label="Email from " + (row["provider_account_email"] or "your Microsoft account")))
    # The person's own Zoom or Webex connection sends a direct message as them.
    for row in conn.execute("SELECT id,provider,provider_account_email FROM meeting_platform_connections WHERE user_id=%s "
                            "AND provider = ANY(%s) ORDER BY provider", (member, list(MESSAGE_LIMITS))).fetchall():
        name = PROVIDERS[row["provider"]]
        options.append(dict(id=str(row["id"]), transport=row["provider"],
                            label=f"{name} message from " + (row["provider_account_email"] or f"your {name} account")))
    # A project Manager can use that project's configured Slack destination.
    for p in detail["projects"]:
        if not managed_project(conn, org, member, p["id"]):
            continue
        for row in conn.execute("SELECT id,display_name,config FROM org_connectors WHERE org_id=%s AND (project_id=%s OR project_id IS NULL) AND enabled "
                                "AND connector_type IN ('slack_signal','slack_comms')", (org,p["id"])).fetchall():
            if row["config"].get("channel_id"):
                options.append(dict(id=str(row["id"]),transport="slack",label="Slack · " + ("#"+row["config"]["channel_name"].lstrip("#") if row["config"].get("channel_name") else row["display_name"])))
    return list({option["id"]: option for option in options}.values())

def prepare(conn, org, member, finding, connection, transport, destination, subject, body, request, jira_comparison=""):
    UUID(request)
    detail = item(conn, org, member, finding)
    if jira_comparison:
        from pmo_agents.jira_date_checks import comparison
        current = comparison(conn, org, detail)
        if not current or current["comparison"] != jira_comparison or detail["status"] not in ("open", "acknowledged"):
            raise ValueError("The dates changed. Reopen this finding to review the current dates.")
    if not body.strip() or len(body)>12000 or len(subject)>200:
        raise ValueError("Write a message of 1–12,000 characters and a subject up to 200 characters.")
    if transport in MESSAGE_LIMITS and len(body) > MESSAGE_LIMITS[transport]:
        raise ValueError(f"{PROVIDERS[transport]} messages can be up to {MESSAGE_LIMITS[transport]:,} characters. Shorten the message.")
    selected = next((c for c in choices(conn, org, member, finding)
                     if c["id"] == connection and c["transport"] == transport), None)
    if not selected:
        raise PermissionError("Choose an available sending account.")
    if transport == "slack":
        destination = fetch_connector_row(conn, org, connection)["config"]["channel_id"]
    elif transport not in PERSON_TRANSPORTS:
        raise ValueError("Choose an available sending account.")
    elif not re.fullmatch(r"[^\s@<>;,]+@[^\s@<>;,]+\.[^\s@<>;,]+", destination) or any(c in subject for c in "\r\n"):
        raise ValueError("Enter one recipient email address and a single-line subject.")
    with conn.transaction():
        conn.execute("INSERT INTO mcp_message_drafts(id,org_id,user_id,finding_id,transport,connection_id,destination,subject,body,jira_comparison) "
                     "VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                     (request,org,member,finding,transport,connection,destination,subject,body,jira_comparison or None))
        row = conn.execute("SELECT * FROM mcp_message_drafts WHERE id=%s AND org_id=%s AND user_id=%s", (request,org,member)).fetchone()
        if not row or (row["jira_comparison"] or "") != jira_comparison or any(str(row[k]) != v for k,v in dict(finding_id=finding,transport=transport,connection_id=connection,
                                                        destination=destination,subject=subject,body=body).items()):
            raise ValueError("This draft number belongs to a different message.")
    return dict(draft_id=request, organization_id=org,viewer_user_id=member,transport=transport,
                destination=destination,subject=subject,body=body,status=row["status"])

def send(connect, org, member, draft_id):
    # Separate connection commits the sending claim before the request to the provider.
    with connect() as conn:
        row = conn.execute("SELECT * FROM mcp_message_drafts WHERE id=%s AND org_id=%s AND user_id=%s FOR UPDATE",
                           (str(UUID(draft_id)),org,member)).fetchone()
        if not row:
            raise PermissionError("This message draft is unavailable.")
        detail = item(conn,org,member,str(row["finding_id"]))
        if row["status"] != "draft":
            return receipt(row,org,member)
        if row["jira_comparison"]:
            from pmo_agents.jira_date_checks import comparison
            current = comparison(conn, org, detail)
            if not current or current["comparison"] != row["jira_comparison"] or detail["status"] not in ("open","acknowledged"):
                raise ValueError("The dates changed. Prepare a new date check.")
        if not any(c["id"] == str(row["connection_id"]) and c["transport"] == row["transport"]
                   for c in choices(conn,org,member,str(row["finding_id"]))):
            raise PermissionError("The sending account is no longer available.")
        connector = platform_token = None
        if row["transport"] in MESSAGE_LIMITS:
            from pmo_agents.meeting_platforms import tools as platform_tools
            connection = platform_tools.fetch_connection(conn, member, str(row["connection_id"]))
            name = PROVIDERS[row["transport"]]
            if connection is None or connection["provider"] != row["transport"]:
                raise PermissionError(f"Your {name} connection was removed. Connect {name} again in Sources.")
            try:
                # Any refreshed token is committed with the sending claim below.
                platform_token = platform_tools.get_valid_access_token(conn, connection, platform_client(row["transport"]))
            except MeetingPlatformAuthError as exc:
                raise PermissionError(str(exc)) from exc
        elif row["transport"] == "slack":
            connector = fetch_connector_row(conn,org,str(row["connection_id"]))
            if connector["config"].get("channel_id") != row["destination"]:
                raise ValueError("The Slack destination changed. Prepare the message again.")
            from pmo_agents.connectors.slack_client import RealSlackClient
            user = conn.execute("SELECT email FROM users WHERE id=%s",(member,)).fetchone()
            emails = RealSlackClient().channel_member_emails(connector["credentials"]["bot_token"], row["destination"])
            if user["email"].lower() not in emails:
                raise PermissionError("Join the configured Slack channel with your Ondatrace email account before sending.")
        conn.execute("UPDATE mcp_message_drafts SET status='sending' WHERE id=%s",(draft_id,))
        conn.commit()
        external_accepted = False
        try:
            if platform_token:
                external = _platform_send(row["transport"], platform_token, row["destination"], row["body"])
            elif connector:
                result = get_connector(connector["connector_type"],connector["config"],connector["credentials"]).send_message(row["destination"],row["body"])
                external = result.external_message_id
            else:
                result = email_tools.send_email(conn,member,str(row["connection_id"]),OutlookClient(),
                                                row["destination"],row["subject"],row["body"])
                if not result["sent"]:
                    raise ValueError("The email provider could not confirm acceptance.")
                external = result["external_message_id"]
        except MessageRefused as exc:
            # A definite refusal: nothing was delivered, so the draft can be sent again once the cause is fixed.
            conn.rollback()
            conn.execute("UPDATE mcp_message_drafts SET status='draft' WHERE id=%s",(draft_id,))
            conn.commit()
            raise PermissionError(str(exc)) from exc
        except Exception:
            conn.rollback()
            conn.execute("UPDATE mcp_message_drafts SET status='uncertain' WHERE id=%s",(draft_id,))
        else:
            conn.execute("UPDATE mcp_message_drafts SET status='accepted',external_message_id=%s,sent_at=now() WHERE id=%s",
                         (external,draft_id))
            external_accepted = True
        if row["jira_comparison"] and external_accepted:
            from pmo_agents.jira_date_checks import publish_status, status_for
            token = row["jira_comparison"]
            status = status_for(conn,row["finding_id"],token,[current["jira_date"],current["approved_date"]])
            publish_status(conn,row["finding_id"],token,current,status)
        row = conn.execute("SELECT * FROM mcp_message_drafts WHERE id=%s",(draft_id,)).fetchone()
        return receipt(row,org,member)

def receipt(row,org,member):
    return dict(organization_id=org,viewer_user_id=member,draft_id=str(row["id"]),status=row["status"],
                destination=row["destination"],transport=row["transport"])


def recent(conn, org, member, finding):
    return [dict(draft_id=str(r["id"]), status=r["status"], destination=r["destination"], transport=r["transport"])
            for r in conn.execute("SELECT id,status,destination,transport FROM mcp_message_drafts "
                                  "WHERE org_id=%s AND user_id=%s AND finding_id=%s ORDER BY created_at DESC LIMIT 3",
                                  (org,member,finding)).fetchall()]


def website_sender_allowed(conn, org, member, finding, *, require_suggest=True):
    from pmo_agents.config import settings
    from pmo_agents.mcp_rollout import permitted_scopes
    allowed = {value.strip() for value in settings.mcp_decide_org_ids.split(",") if value.strip()}
    if not settings.mcp_decide_enabled or org not in allowed:
        return False
    required = ["read", "suggest", "decide"] if require_suggest else ["read", "decide"]
    if not set(required).issubset(permitted_scopes(conn, org, required, member)):
        return False
    grant = conn.execute("SELECT 1 FROM mcp_grants WHERE org_id=%s AND user_id=%s AND revoked_at IS NULL "
                         "AND scopes @> %s::text[] LIMIT 1", (org,member,required)).fetchone()
    if not grant:
        return False
    detail = item(conn, org, member, finding)
    return any(managed_project(conn,org,member,project["id"]) for project in detail["projects"])
