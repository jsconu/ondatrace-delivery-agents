"""Review states beyond a project manager's own confirm or dismiss (pilot spec, "Review states").

- The project manager confirms: accepting a suggestion (state_change_execution) is the only thing that
  makes it a confirmed project fact. A leader who isn't on the project can't confirm it for them.
- A leader acknowledges (seen) or escalates (wants action). Neither confirms anything.
- Either side disputes, with a reason both can see. A disputed item stops counting as confirmed until
  someone resolves the dispute; its history stays.

Every action is recorded with who took it (attention_item_actions, append-only), and the project
manager sees what leaders did on their projects' items on their own Today (`from_others`).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

ACTIONS = {"acknowledge": "Acknowledged", "escalate": "Escalated", "dispute": "Disputed",
           "resolve_dispute": "Dispute resolved"}
LEADER_ACTIONS = ("acknowledge", "escalate")


def record(conn, org_id: str, item_type: str, item_id: str, actor_user_id: str, action: str,
           reason: str | None = None) -> None:
    if action not in ACTIONS:
        raise ValueError("Unknown action.")
    reason = (reason or "").strip()[:500] or None
    if action == "dispute" and not reason:
        raise ValueError("Say what's wrong, so the other person can see why it's disputed.")
    if action == "resolve_dispute" and str(item_id) not in disputed(conn, org_id, item_type, [str(item_id)]):
        raise ValueError("That isn't disputed.")
    conn.execute("INSERT INTO attention_item_actions (org_id, item_type, item_id, action, reason, actor_user_id) "
                 "VALUES (%s, %s, %s, %s, %s, %s)", (org_id, item_type, str(item_id), action, reason, actor_user_id))


def history(conn, org_id: str, item_type: str, item_id: str) -> list[dict]:
    """Every action on the item, oldest first, with who took it."""
    return [dict(r, label=ACTIONS[r["action"]]) for r in conn.execute(
        "SELECT a.action, a.reason, a.created_at, COALESCE(u.email, 'a former member') AS actor "
        "FROM attention_item_actions a LEFT JOIN users u ON u.id = a.actor_user_id "
        "WHERE a.org_id = %s AND a.item_type = %s AND a.item_id = %s ORDER BY a.id",
        (org_id, item_type, str(item_id))).fetchall()]


def disputed(conn, org_id: str, item_type: str, item_ids: list[str]) -> set[str]:
    """Among these items, the ones whose latest dispute hasn't been resolved."""
    if not item_ids:
        return set()
    return {r["item_id"] for r in conn.execute(
        "SELECT DISTINCT ON (item_id) item_id, action FROM attention_item_actions "
        "WHERE org_id = %s AND item_type = %s AND item_id = ANY(%s) AND action IN ('dispute', 'resolve_dispute') "
        "ORDER BY item_id, id DESC", (org_id, item_type, [str(i) for i in item_ids])).fetchall()
        if r["action"] == "dispute"}


def leads_without_managing(conn, org_id: str, user_id: str, project_ids: list[str]) -> bool:
    """Whether `user_id` is a leader looking at projects they don't run: they acknowledge or escalate
    rather than confirm. A project nobody is set to run is confirmed by whoever looks after it."""
    row = conn.execute("SELECT work_role FROM user_orgs WHERE org_id = %s AND user_id = %s",
                       (org_id, user_id)).fetchone()
    if not row or row["work_role"] != "leader" or not project_ids:
        return False
    staffed = conn.execute(
        "SELECT bool_or(m.user_id = %s) AS mine, count(*) AS members FROM project_members m "
        "JOIN projects p ON p.id = m.project_id WHERE p.org_id = %s AND m.project_id = ANY(%s::uuid[])",
        (user_id, org_id, [str(p) for p in project_ids])).fetchone()
    return bool(staffed["members"]) and not staffed["mine"]


def from_others(conn, org_id: str, viewer_user_id: str, can_see, *, days: int = 7, limit: int = 10) -> list[dict]:
    """Recent actions other people took on items this viewer can see in their own projects, newest
    first: how a project manager hears that a leader acknowledged, escalated or disputed something.
    `can_see(item_type, item_id)`: the viewer's AttentionView rule."""
    since = datetime.now(timezone.utc) - timedelta(days=days)
    rows = conn.execute(
        "SELECT a.item_type, a.item_id, a.action, a.reason, a.created_at, COALESCE(u.email, 'a former member') AS actor "
        "FROM attention_item_actions a LEFT JOIN users u ON u.id = a.actor_user_id "
        "WHERE a.org_id = %s AND a.created_at > %s AND a.actor_user_id IS DISTINCT FROM %s ORDER BY a.id DESC LIMIT 50",
        (org_id, since, viewer_user_id)).fetchall()
    out = []
    for r in rows:
        if can_see(r["item_type"], r["item_id"]):
            out.append(dict(r, label=ACTIONS[r["action"]]))
        if len(out) >= limit:
            break
    return out
