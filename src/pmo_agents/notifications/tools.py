"""Shared org-wide notifications inbox (Phase 31) -- one table/module for both periodic digests
(kind='digest') and milestone alerts (kind='milestone_stress'/'milestone_success'). Written to by
Orchestrator (milestone_stress), the schedule webapp route (milestone_success), and the digest
package (digest); read/reviewed by any org member via webapp/routes/notifications.py -- no
per-user targeting exists anywhere in this codebase (confirmed: no per-user preference column on
`users`), so this is necessarily a shared inbox, not per-user delivery.
"""

from __future__ import annotations


def list_org_member_emails(conn, org_id: str) -> list[str]:
    """Every member's email for an org -- v1 emails ALL org members on every new notification, no
    per-user preference exists yet (stated plainly as a deliberate v1 simplification, matching
    this app's existing "no roles/SSO yet" honesty elsewhere). Lives here, not webapp/queries.py,
    because orchestrator_agent/agent.py (a CLI-invoked, non-webapp entry point) needs it too --
    src/pmo_agents/ never imports from webapp/, only the reverse."""
    rows = conn.execute(
        "SELECT u.email FROM users u JOIN user_orgs uo ON uo.user_id = u.id WHERE uo.org_id = %s",
        (org_id,),
    ).fetchall()
    return [r["email"] for r in rows]


def fetch_notifications(conn, org_id: str, status: str | None = None) -> list[dict]:
    if status is not None:
        rows = conn.execute(
            "SELECT * FROM notifications WHERE org_id = %s AND status = %s ORDER BY created_at DESC",
            (org_id, status),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM notifications WHERE org_id = %s ORDER BY created_at DESC", (org_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def fetch_notification(conn, org_id: str, notification_id: str) -> dict | None:
    """Single-row sibling of fetch_notifications -- powers the docs-export route (Phase 55), which
    needs one specific notification's own title/body/kind, not the whole inbox list."""
    row = conn.execute(
        "SELECT * FROM notifications WHERE id = %s AND org_id = %s", (notification_id, org_id),
    ).fetchone()
    return dict(row) if row else None


def fetch_unread_notification_count(conn, org_id: str) -> int:
    row = conn.execute(
        "SELECT count(*) AS n FROM notifications WHERE org_id = %s AND status = 'unread'", (org_id,)
    ).fetchone()
    return row["n"]


def mark_notification_read(conn, org_id: str, notification_id: str) -> dict:
    """Org-ownership-checked update -- mirrors webapp/queries.py::dismiss_project_suggestion's
    pattern. Returns whether a row was actually updated, so the route can 404 on a bogus/foreign id.
    Only transitions FROM 'unread' -- marking an already-dismissed notification "read" would be a
    step backward, not a real state a reviewer wants."""
    result = conn.execute(
        "UPDATE notifications SET status = 'read' WHERE id = %s AND org_id = %s AND status = 'unread'",
        (notification_id, org_id),
    )
    return {"updated": result.rowcount > 0}


def dismiss_notification(conn, org_id: str, notification_id: str) -> dict:
    result = conn.execute(
        "UPDATE notifications SET status = 'dismissed' WHERE id = %s AND org_id = %s "
        "AND status != 'dismissed'",
        (notification_id, org_id),
    )
    return {"updated": result.rowcount > 0}


def create_milestone_stress_notification(
    conn, org_id: str, project_id: str, milestone: dict, days_until: int,
) -> dict:
    """INSERT ... ON CONFLICT (project_id, milestone_id, kind) WHERE status IN ('unread','read')
    DO NOTHING -- the partial unique index makes this naturally idempotent per cycle, no
    application-level pre-check needed. `milestone`: {"id", "name", "target_date"}."""
    title = f"Milestone approaching: {milestone['name']}"
    body = (
        f"\"{milestone['name']}\" is due {milestone['target_date']} ({days_until} day(s) away) "
        f"and is not yet marked done."
    )
    row = conn.execute(
        "INSERT INTO notifications (org_id, project_id, milestone_id, kind, title, body) "
        "VALUES (%s, %s, %s, 'milestone_stress', %s, %s) "
        "ON CONFLICT (project_id, milestone_id, kind) WHERE status IN ('unread', 'read') "
        "DO NOTHING RETURNING id",
        (org_id, project_id, milestone["id"], title, body),
    ).fetchone()
    # title/body are returned alongside id so a caller (e.g. the email-notification wiring in
    # Phase 47.4) can reuse the exact same text rather than reconstructing it -- a "created: False"
    # (deduped by the partial unique index) still returns the text, since a caller may want to know
    # what WOULD have been sent even when it wasn't a fresh notification.
    return {"created": row is not None, "id": str(row["id"]) if row else None, "title": title, "body": body}


def create_milestone_success_notification(conn, org_id: str, project_id: str, milestone: dict) -> dict:
    """Same INSERT shape, kind='milestone_success' -- a milestone only ever completes once in
    practice, but reuses the same ON CONFLICT DO NOTHING for defense-in-depth, not because it's
    expected to fire twice. `milestone`: {"id", "name"}."""
    title = f"Milestone completed: {milestone['name']}"
    body = f"\"{milestone['name']}\" has been marked completed."
    row = conn.execute(
        "INSERT INTO notifications (org_id, project_id, milestone_id, kind, title, body) "
        "VALUES (%s, %s, %s, 'milestone_success', %s, %s) "
        "ON CONFLICT (project_id, milestone_id, kind) WHERE status IN ('unread', 'read') "
        "DO NOTHING RETURNING id",
        (org_id, project_id, milestone["id"], title, body),
    ).fetchone()
    return {"created": row is not None, "id": str(row["id"]) if row else None, "title": title, "body": body}


_PROVIDER_NAMES = {"google": "Google", "microsoft": "Microsoft"}


def create_connection_reauth_notification(
    conn, org_id: str, connection_id: str, provider: str, what: str, account_email: str | None,
) -> dict:
    """A personal calendar or email connection stopped working (the user revoked access, or the
    refresh token expired), and pulling it can no longer succeed until they reconnect. `what` is
    "calendar" or "email". The partial unique index allows at most one live notice per connection,
    so the pull noticing on every run creates it once; it is dismissed automatically when the
    connection recovers (dismiss_connection_reauth_notifications)."""
    provider_name = _PROVIDER_NAMES.get(provider, provider)
    account = f" ({account_email})" if account_email else ""
    title = f"{what.capitalize()} connection needs reconnecting"
    body = (
        f"The {provider_name} {what} connection{account} stopped working, most likely because "
        f"access was revoked or expired, so nothing is being pulled from it. Reconnect it from "
        f"My {what.capitalize()} to resume."
    )
    row = conn.execute(
        "INSERT INTO notifications (org_id, connection_id, kind, title, body) "
        "VALUES (%s, %s, 'connection_reauth', %s, %s) "
        "ON CONFLICT (org_id, connection_id, kind) WHERE connection_id IS NOT NULL "
        "AND status IN ('unread', 'read') DO NOTHING RETURNING id",
        (org_id, connection_id, title, body),
    ).fetchone()
    return {"created": row is not None, "id": str(row["id"]) if row else None}


def dismiss_connection_reauth_notifications(conn, connection_id: str) -> int:
    """The connection works again, so its notice is stale. Returns how many were dismissed."""
    result = conn.execute(
        "UPDATE notifications SET status = 'dismissed' WHERE connection_id = %s "
        "AND kind = 'connection_reauth' AND status != 'dismissed'",
        (connection_id,),
    )
    return result.rowcount
