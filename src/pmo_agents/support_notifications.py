"""Minimal customer acknowledgments; notification delivery never changes response deadlines."""

from datetime import timedelta
from urllib.parse import urlsplit, urlunsplit

from pmo_agents.support import product_help
from pmo_agents.support_cases import _now


def queue(conn, *, now=None):
    now = _now(now)
    rows = conn.execute(
        """INSERT INTO support_case_notifications(event_id,next_attempt_at)
        SELECT e.id,%s FROM support_case_events e
        WHERE e.kind IN ('created','customer_reply','human_response')
        ON CONFLICT DO NOTHING RETURNING event_id""",
        (now,),
    ).fetchall()
    return len(rows)


def dispatch(conn, sender, *, base_url="", now=None):
    now = _now(now)
    validated_base = product_help(portal_url=base_url)["portal_url"]
    if validated_base:
        parsed = urlsplit(validated_base)
        safe_base = urlunsplit((parsed.scheme,parsed.netloc,parsed.path.rstrip("/"),"",""))
    else:
        safe_base = ""
    rows = conn.execute(
        """SELECT n.*,e.kind,e.occurred_at,c.id AS case_id,c.org_id,
        c.first_response_due_at,c.response_due_at,c.needs_reply_since,c.resolved_at,c.next_update_at,
        u.email,u.email_verified_at,
        EXISTS(SELECT 1 FROM user_orgs m WHERE m.org_id=c.org_id AND m.user_id=c.reporter_id) AS member
        FROM support_case_notifications n JOIN support_case_events e ON e.id=n.event_id
        JOIN support_cases c ON c.id=e.case_id LEFT JOIN users u ON u.id=c.reporter_id
        WHERE n.sent_at IS NULL AND n.cancelled_at IS NULL AND n.next_attempt_at <= %s
        ORDER BY n.next_attempt_at,n.event_id FOR UPDATE OF n SKIP LOCKED LIMIT 25""",
        (now,),
    ).fetchall()
    result = {"sent": 0, "failed": 0, "unconfigured": 0, "unverified": 0, "cancelled": 0}
    for row in rows:
        if not row["member"] or not row["email"]:
            conn.execute(
                "UPDATE support_case_notifications SET cancelled_at=%s WHERE event_id=%s",
                (now, row["event_id"]),
            )
            result["cancelled"] += 1
            continue
        address = product_help(email=row["email"])["support_email"]
        if not row["email_verified_at"] or not address:
            conn.execute(
                """UPDATE support_case_notifications SET next_attempt_at=%s,last_error='unverified_contact'
                            WHERE event_id=%s""",
                (now + timedelta(hours=1), row["event_id"]),
            )
            result["unverified"] += 1
            continue
        if not sender.configured:
            conn.execute(
                """UPDATE support_case_notifications SET next_attempt_at=%s,last_error='missing_configuration'
                            WHERE event_id=%s""",
                (now + timedelta(minutes=5), row["event_id"]),
            )
            result["unconfigured"] += 1
            continue
        if row["kind"] == "human_response":
            text = f"A human response was recorded for your case at {row['occurred_at'].isoformat()}. Open the case to read it."
        else:
            text = f"We saved your support update at {row['occurred_at'].isoformat()}."
        # Delivery can be delayed; never describe the old event's deadline as still awaiting reply.
        if row["resolved_at"]:
            text += f"\nYou marked this case resolved at {row['resolved_at'].isoformat()}."
        elif row["needs_reply_since"]:
            text += f"\nYour current human reply deadline is {row['response_due_at'].isoformat()}."
        else:
            text += "\nA human response is on record."
            if row["next_update_at"]:
                text += f" The next promised update is {row['next_update_at'].isoformat()}."
        text += "\nYour case number is " + str(row["case_id"]) + "."
        if safe_base:
            text += f"\nOpen your case: {safe_base}/support/cases/{row['org_id']}/{row['case_id']}"
        else:
            text += "\nSign in to Ondatrace and open Your support cases."
        text += "\nThis is an automated receipt. It does not count as a human response. Use the support contact from your welcome message for further help."
        error = ""
        try:
            accepted = (
                sender.send([address], f"Ondatrace support case {row['case_id']}", text) is True
            )
        except Exception as exc:
            accepted, error = False, type(exc).__name__
        if accepted:
            conn.execute(
                "UPDATE support_case_notifications SET sent_at=%s,last_error=NULL WHERE event_id=%s",
                (now, row["event_id"]),
            )
            result["sent"] += 1
        else:
            attempts = row["attempts"] + 1
            conn.execute(
                """UPDATE support_case_notifications SET attempts=%s,last_error=%s,next_attempt_at=%s
                WHERE event_id=%s""",
                (
                    attempts,
                    error or "not_accepted",
                    now + timedelta(minutes=min(60, 2 ** min(attempts, 6))),
                    row["event_id"],
                ),
            )
            result["failed"] += 1
    return result
