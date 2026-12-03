"""A person snoozes a Today item off their own Today until a date (migration 106).

Snoozing is personal and temporary: the item stays open, every other member still sees it, and it
comes back on its own when the date passes. It never resolves anything. Critical items can't be
snoozed. A scheduled review (personal_follow_ups.py) is the other tool: it adds a reminder and hides
nothing.

Callers check that the person may see the item (AttentionView) before snoozing it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

CHOICES = {1: "Until tomorrow", 3: "For 3 days", 7: "For a week"}

Item = tuple[str, str]


def snooze(conn, org_id: str, user_id: str, item_type: str, item_id: str, days: int, severity: str | None,
           now: datetime | None = None) -> datetime:
    if days not in CHOICES:
        raise ValueError("Choose how long to snooze it.")
    if severity == "critical":
        raise ValueError("Critical items can't be snoozed.")
    until = (now or datetime.now(timezone.utc)) + timedelta(days=days)
    conn.execute(
        "INSERT INTO attention_snoozes (org_id, user_id, item_type, item_id, snoozed_until) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (org_id, user_id, item_type, item_id) DO UPDATE SET snoozed_until = EXCLUDED.snoozed_until, "
        "created_at = now()",
        (org_id, user_id, item_type, item_id, until),
    )
    return until


def unsnooze(conn, org_id: str, user_id: str, item_type: str, item_id: str) -> None:
    conn.execute(
        "DELETE FROM attention_snoozes WHERE org_id = %s AND user_id = %s AND item_type = %s AND item_id = %s",
        (org_id, user_id, item_type, item_id),
    )


def active(conn, org_id: str, user_id: str, now: datetime | None = None) -> dict[Item, datetime]:
    """This person's snoozed items that haven't come back yet, with when they will."""
    rows = conn.execute(
        "SELECT item_type, item_id, snoozed_until FROM attention_snoozes "
        "WHERE org_id = %s AND user_id = %s AND snoozed_until > %s ORDER BY snoozed_until",
        (org_id, user_id, now or datetime.now(timezone.utc)),
    ).fetchall()
    return {(r["item_type"], str(r["item_id"])): r["snoozed_until"] for r in rows}
