"""What an invitation to join an organization is, and for how long, in one place.

An invitation is open from the moment it is sent until it is accepted or its link expires (LIFETIME). Only open
invitations take a seat (billing/seats.py) and only open ones can be accepted (webapp/queries/members.py). The Members
page also lists ones that expired recently, so an admin can see the link ran out and send it again; those take no
seat. Sending again replaces the link (create_org_member_invite).
"""
from __future__ import annotations

import uuid
from datetime import timedelta

LIFETIME = timedelta(days=3)
LIFETIME_DAYS = LIFETIME.days
SHOW_EXPIRED_FOR = timedelta(days=7)


def open_sql(alias: str = "") -> str:
    """SQL predicate: this invitation is open (not accepted, link still works)."""
    a = f"{alias}." if alias else ""
    return f"{a}accepted_at IS NULL AND {a}expires_at > now()"


def waiting(conn, org_id: str) -> list[dict]:
    """Invitations nobody has accepted yet, newest first: open ones, plus ones that expired within SHOW_EXPIRED_FOR
    (marked expired). Never returns the token."""
    rows = conn.execute(
        """SELECT i.id, i.email, i.created_at, i.expires_at, i.expires_at <= now() AS expired,
                  u.email AS invited_by_email
           FROM org_member_invites i LEFT JOIN users u ON u.id = i.invited_by
           WHERE i.org_id = %s AND i.accepted_at IS NULL AND i.expires_at > now() - %s
           ORDER BY i.created_at DESC, i.id""",
        (org_id, SHOW_EXPIRED_FOR),
    ).fetchall()
    return [dict(r) for r in rows]


def open_invitation_email(conn, org_id: str, invite_id: str | None) -> str | None:
    """The address of one open invitation in this organization, for the "sent" confirmation."""
    try:
        invite_id = str(uuid.UUID(str(invite_id)))
    except (ValueError, TypeError):
        return None
    row = conn.execute(f"SELECT email FROM org_member_invites WHERE id = %s AND org_id = %s AND {open_sql()}",
                       (invite_id, org_id)).fetchone()
    return row["email"] if row else None
