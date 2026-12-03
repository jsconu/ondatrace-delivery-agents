"""Human scheduling within the allowed pilot, checked for Manager and explicit Decide authority."""
import json
import re
from datetime import datetime, timezone
from uuid import UUID
from pmo_agents import mcp_messages
from pmo_agents.meeting_platforms import tools
from pmo_agents.meeting_platforms.base import MessageRefused, MeetingPlatformAuthError

def _previous(row,org,member,payload):
    if str(row["org_id"]) != org or str(row["user_id"]) != member or row["payload"] != payload:
        raise ValueError("This meeting request number was used for different details.")
    return receipt(row,org,member)

def schedule(connect, org, member, finding, connection, title, agenda, start_at, duration, invitees, request_id):
    request_id, finding, connection = str(UUID(request_id)), str(UUID(finding)), str(UUID(connection))
    start = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
    if start.tzinfo is None:
        raise ValueError("Choose a meeting time with a timezone.")
    if not 5 <= duration <= 480 or not title.strip() or len(title)>200 or len(agenda)>4000:
        raise ValueError("Choose a title up to 200 characters, an agenda up to 4,000, and a duration of 5–480 minutes.")
    people = list(dict.fromkeys(email.strip().lower() for email in re.split(r"[,;\s]+",invitees) if email.strip()))
    if not 1 <= len(people) <= 20 or any(not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+", email) for email in people):
        raise ValueError("Enter 1–20 invitee email addresses.")
    start = start.astimezone(timezone.utc)
    payload = dict(finding=finding, connection=connection, title=title, agenda=agenda, start=start.isoformat(), duration=duration, invitees=people)
    with connect() as conn:
        # Check the explicit org allowlist, an assigned project Manager role, active Decide grant and evidence access.
        if not mcp_messages.website_sender_allowed(conn,org,member,finding,require_suggest=False):
            raise PermissionError("Scheduling requires a project Manager assignment and Decide permission in the enabled pilot.")
        previous = conn.execute("SELECT * FROM mcp_meeting_actions WHERE id=%s FOR UPDATE",(request_id,)).fetchone()
        if previous:
            return _previous(previous,org,member,payload)
        if start <= datetime.now(timezone.utc):
            raise ValueError("Choose a future meeting time.")
        account = tools.fetch_connection(conn,member,connection)
        if not account or account["provider"] not in ("zoom","webex"):
            raise PermissionError("Choose your own connected Zoom or Webex host account.")
        client = mcp_messages.platform_client(account["provider"])
        try:
            token = tools.get_valid_access_token(conn,account,client)
        except MeetingPlatformAuthError as exc:
            raise PermissionError("Reconnect your meeting host account before scheduling.") from exc
        inserted = conn.execute("INSERT INTO mcp_meeting_actions(id,org_id,user_id,finding_id,payload,status) "
                     "VALUES(%s,%s,%s,%s,%s::jsonb,'creating') ON CONFLICT DO NOTHING RETURNING id",
                     (request_id,org,member,finding,json.dumps(payload))).fetchone()
        if not inserted:
            return _previous(conn.execute("SELECT * FROM mcp_meeting_actions WHERE id=%s",(request_id,)).fetchone(),org,member,payload)
        conn.commit()
        try:
            created = client.create_meeting(token,title,agenda,start,duration,people)
        except MessageRefused:
            conn.execute("UPDATE mcp_meeting_actions SET status='failed' WHERE id=%s",(request_id,))
            return receipt(conn.execute("SELECT * FROM mcp_meeting_actions WHERE id=%s",(request_id,)).fetchone(),org,member)
        except Exception:
            conn.rollback()
            conn.execute("UPDATE mcp_meeting_actions SET status='uncertain' WHERE id=%s",(request_id,))
            return receipt(conn.execute("SELECT * FROM mcp_meeting_actions WHERE id=%s",(request_id,)).fetchone(),org,member)
        invitations = {email:"pending" for email in people} if account["provider"] == "zoom" else {email:"requested" for email in people}
        conn.execute("UPDATE mcp_meeting_actions SET status='scheduled',meeting_id=%s,join_url=%s,invitations=%s::jsonb WHERE id=%s",
                     (created["id"],created["join_url"],json.dumps(invitations),request_id))
        conn.commit()
        if account["provider"] == "zoom":
            invitation = f"{title}\n{start.isoformat()} · {duration} minutes\nJoin: {created['join_url']}"
            for email in people:
                conn.execute("UPDATE mcp_meeting_actions SET invitations=invitations || %s::jsonb WHERE id=%s",
                             (json.dumps({email:"sending"}),request_id))
                conn.commit()
                try:
                    client.send_chat_message(token,email,invitation)
                    state = "accepted"
                except MessageRefused:
                    state = "refused"
                except Exception:
                    state = "uncertain"
                conn.execute("UPDATE mcp_meeting_actions SET invitations=invitations || %s::jsonb WHERE id=%s",
                             (json.dumps({email:state}),request_id))
                conn.commit()
            conn.execute("UPDATE mcp_meeting_actions SET status=CASE WHEN EXISTS "
                         "(SELECT 1 FROM jsonb_each_text(invitations) WHERE value <> 'accepted') THEN 'partial' ELSE 'scheduled' END WHERE id=%s",
                         (request_id,))
        return receipt(conn.execute("SELECT * FROM mcp_meeting_actions WHERE id=%s",(request_id,)).fetchone(),org,member)

def receipt(row,org,member):
    return dict(organization_id=org,viewer_user_id=member,request_id=str(row["id"]),status=row["status"],
                join_url=row["join_url"],invitations=row["invitations"])


def recent(conn, org, member, finding):
    return [{"request_id": str(row["id"]), "status": row["status"], "join_url": row["join_url"],
             "title": row["payload"]["title"], "start_at": row["payload"]["start"], "invitations": row["invitations"]}
            for row in conn.execute("SELECT * FROM mcp_meeting_actions WHERE org_id=%s AND user_id=%s AND finding_id=%s "
                                    "ORDER BY created_at DESC LIMIT 3", (org,member,finding)).fetchall()]
