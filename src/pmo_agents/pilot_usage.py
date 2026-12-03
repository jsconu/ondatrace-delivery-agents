"""Pilot usage per person (docs/pilot-spec.md, "What the pilot measures" > Usage): counts and dates
only, never content. The leader and the Owner see everyone; anyone else sees only their own row.
People are listed alphabetically, never ranked.

- Tools connected: the person's own email, calendar, meeting and document connections (provider
  names only). Org tools belong to the organization, so they're counted once for everyone.
- Last active: the latest of their sign-in activity and pages viewed in this organization.
- Reviews: proposals they accepted, rejected or deferred, review actions on items (acknowledge,
  escalate, dispute, resolve), and share-or-keep choices on their own sources.
- Time checks answered: which of baseline, week 4 and week 8 they've done (pilot_time).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

WEEK = timedelta(days=7)

# (table, what it is) for a person's own connections.
_PERSONAL = (("user_email_connections", "Email"), ("user_calendar_connections", "Calendar"),
             ("meeting_platform_connections", "Meetings"), ("user_docs_connections", "Documents"))
_PROVIDERS = {"outlook": "Outlook", "gmail": "Gmail", "google": "Google", "microsoft": "Microsoft",
              "zoom": "Zoom", "teams": "Teams", "webex": "Webex", "google_meet": "Google Meet"}


def can_see_everyone(membership: dict | None, role: str | None) -> bool:
    return bool(membership and membership.get("is_owner")) or role == "leader"


def _tools(conn, user_ids: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {u: [] for u in user_ids}
    for table, kind in _PERSONAL:
        for r in conn.execute(f"SELECT user_id, provider FROM {table} WHERE user_id = ANY(%s::uuid[]) ORDER BY provider",
                              (user_ids,)).fetchall():
            out[str(r["user_id"])].append(f"{kind} ({_PROVIDERS.get(r['provider'], r['provider'].replace('_', ' ').title())})")
    return out


def _reviews(conn, org_id: str, people: list[dict], since: datetime | None) -> dict[str, int]:
    """Review actions per person, since a time or ever."""
    after = since or datetime(1970, 1, 1, tzinfo=timezone.utc)
    ids = [p["user_id"] for p in people]
    counts = {u: 0 for u in ids}
    by_email = {p["email"]: p["user_id"] for p in people}
    for r in conn.execute("SELECT reviewed_by, count(*) AS n FROM state_change_proposals WHERE org_id = %s "
                          "AND reviewed_by = ANY(%s) AND reviewed_at >= %s GROUP BY 1",
                          (org_id, list(by_email), after)).fetchall():
        counts[by_email[r["reviewed_by"]]] += r["n"]
    for sql in ("SELECT actor_user_id AS who, count(*) AS n FROM attention_item_actions WHERE org_id = %s "
                "AND actor_user_id = ANY(%s::uuid[]) AND created_at >= %s GROUP BY 1",
                "SELECT decided_by AS who, count(*) AS n FROM source_share_decisions WHERE org_id = %s "
                "AND decided_by = ANY(%s::uuid[]) AND decided_at >= %s GROUP BY 1"):
        for r in conn.execute(sql, (org_id, ids, after)).fetchall():
            counts[str(r["who"])] += r["n"]
    return counts


def _last_active(conn, org_id: str, user_ids: list[str]) -> dict[str, datetime | None]:
    # A sign-in session belongs to the person, not to any particular organization.
    # Exposing its last_seen_at would reveal visits to their other workspaces. Only
    # show activity actually attributed to this organization. If analytics is opted
    # out or no page was recorded, show no last-active timestamp.
    rows = conn.execute(
        "SELECT u.id AS user_id, (SELECT max(v.viewed_at) FROM page_views v "
        "WHERE v.user_id = u.id AND v.org_id = %s) AS at "
        "FROM users u WHERE u.id = ANY(%s::uuid[])", (org_id, user_ids)).fetchall()
    return {str(r["user_id"]): r["at"] for r in rows}


def _time_checks(conn, org_id: str, user_ids: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {u: [] for u in user_ids}
    for r in conn.execute("SELECT user_id, checkpoint FROM pilot_time_checks WHERE org_id = %s AND user_id = ANY(%s::uuid[]) "
                          "ORDER BY created_at", (org_id, user_ids)).fetchall():
        out[str(r["user_id"])].append(r["checkpoint"])
    return out


def org_tools(conn, org_id: str) -> int:
    return conn.execute("SELECT count(*) AS n FROM org_connectors WHERE org_id = %s AND enabled", (org_id,)).fetchone()["n"]


def people(conn, org_id: str, *, only_user_id: str | None = None, now: datetime | None = None) -> list[dict]:
    """One row per person in the organization (or only `only_user_id`), alphabetical."""
    sql = ("SELECT u.id AS user_id, u.email, uo.work_role, uo.created_at AS joined FROM user_orgs uo "
           "JOIN users u ON u.id = uo.user_id WHERE uo.org_id = %s")
    params: list = [org_id]
    if only_user_id:
        sql += " AND uo.user_id = %s"
        params.append(only_user_id)
    rows = [dict(r, user_id=str(r["user_id"])) for r in conn.execute(sql + " ORDER BY lower(u.email)", params).fetchall()]
    if not rows:
        return []
    ids = [r["user_id"] for r in rows]
    now = now or datetime.now(timezone.utc)
    tools, active, checks = _tools(conn, ids), _last_active(conn, org_id, ids), _time_checks(conn, org_id, ids)
    week, ever = _reviews(conn, org_id, rows, now - WEEK), _reviews(conn, org_id, rows, None)
    return [{**r, "tools": tools[r["user_id"]], "last_active": active.get(r["user_id"]),
             "reviews_week": week[r["user_id"]], "reviews_total": ever[r["user_id"]],
             "time_checks": checks[r["user_id"]]} for r in rows]
