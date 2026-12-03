"""The Project Signal Agent's org-level review queue: a pasted message becomes an inbox_messages
row, which the agent may later flag as a real new-project suggestion."""

from __future__ import annotations

from pmo_agents.source_access import can_read_messages


def insert_inbox_message(conn, org_id: str, source: str, author: str | None, body: str) -> str:
    """Pasting a message into the inbox is a pure DB write, zero LLM cost -- project_signal_agent
    itself never writes here, only reads/marks-reviewed, so this genuinely is a webapp-owned write
    path, unlike scope_decisions_queue (owned/written by backlog_ba/tools.py)."""
    row = conn.execute(
        "INSERT INTO inbox_messages (org_id, source, author, body) VALUES (%s, %s, %s, %s) RETURNING id",
        (org_id, source, author, body),
    ).fetchone()
    return str(row["id"])


def fetch_open_project_suggestions(conn, org_id: str, viewer_user_id: str | None = None) -> list[dict]:
    rows = conn.execute(
        "SELECT ps.*, im.body AS message_body, im.source AS message_source FROM project_suggestions ps "
        "JOIN inbox_messages im ON im.id = ps.inbox_message_id AND im.org_id = ps.org_id "
        "WHERE ps.org_id = %s AND im.source_state = 'current' AND ps.status = 'open' ORDER BY ps.created_at DESC",
        (org_id,),
    ).fetchall()
    return [dict(r) for r in rows if viewer_user_id is None or
            can_read_messages(conn, org_id, viewer_user_id, [str(r["inbox_message_id"])])]


def dismiss_project_suggestion(conn, org_id: str, suggestion_id: str, viewer_user_id: str | None = None) -> bool:
    """Org-ownership-checked update -- mirrors fetch_project's org_id+id pattern. Returns whether a
    row was actually updated, so the route can 404 on a bogus/foreign id."""
    if viewer_user_id is not None:
        row = conn.execute("SELECT inbox_message_id FROM project_suggestions WHERE org_id = %s AND id = %s",
                           (org_id, suggestion_id)).fetchone()
        if not row or not row["inbox_message_id"] or not can_read_messages(conn, org_id, viewer_user_id, [str(row["inbox_message_id"])]):
            return False
    result = conn.execute(
        "UPDATE project_suggestions SET status = 'dismissed' WHERE id = %s AND org_id = %s",
        (suggestion_id, org_id),
    )
    return result.rowcount > 0
