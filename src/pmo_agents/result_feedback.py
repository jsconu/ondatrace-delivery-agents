"""'This is wrong' reports on Today items (migration 074).

A member who thinks a finding, proposed change or decision is wrong, irrelevant or missing context
says so from the item's page. Reports go to operators on /admin/feedback, beside page feedback, so
a bad result reaches a person instead of quietly eroding trust. The item's headline is saved with
the report so it still reads after the item is resolved.
"""

from __future__ import annotations

# Each reason says what to adjust: the facts, the project it was attached to, its timing, or its
# priority. Order is the order shown on the item page.
REASONS = {
    "wrong": "It's wrong",
    "wrong_project": "It's about the wrong project",
    "already_handled": "It's already been handled",
    "not_a_priority": "It's right, but not a priority",
    "not_relevant": "Not relevant to me",
    "missing_context": "It's missing context",
    "other": "Something else",
}
MAX_NOTE_LENGTH = 2000


def record(conn, org_id: str, item_type: str, item_id: str, user: dict, reason: str, note: str | None,
           headline: str | None) -> None:
    if reason not in REASONS:
        raise ValueError("unknown reason")
    note = (note or "").strip()[:MAX_NOTE_LENGTH] or None
    conn.execute(
        "INSERT INTO result_feedback (org_id, item_type, item_id, user_id, user_email, reason, note, headline) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (org_id, item_type, item_id, user["id"], user["email"], reason, note, headline),
    )
    from pmo_agents.portfolio_intelligence import calibration
    if reason in ('not_a_priority', 'not_relevant') and calibration.enabled(conn, org_id, str(user['id'])):
        from pmo_agents.portfolio_intelligence.attention_view import AttentionView
        item = AttentionView(conn, org_id, str(user['id'])).item(item_type, str(item_id))
        if item:
            calibration.record(conn, org_id, str(user['id']), item, -1, reason=reason)
    else:
        # A later truth/timing report cancels only this report's priority sample.
        # Preserve independent explicit helpfulness ratings and the operator report.
        conn.execute("DELETE FROM attention_feedback WHERE org_id=%s AND user_id=%s AND item_type=%s AND item_id=%s "
                     "AND feedback_origin='result_report'", (org_id, user['id'], item_type, item_id))


def list_reports(conn, status: str | None = None) -> list[dict]:
    rows = conn.execute(
        "SELECT f.*, o.name AS org_name FROM result_feedback f JOIN orgs o ON o.id = f.org_id "
        "WHERE (%(status)s::text IS NULL OR f.status = %(status)s) ORDER BY f.created_at DESC LIMIT 200",
        {"status": status},
    ).fetchall()
    return [{**dict(r), "reason_label": REASONS.get(r["reason"], r["reason"])} for r in rows]


def mark_reviewed(conn, report_id: str) -> None:
    conn.execute("UPDATE result_feedback SET status = 'reviewed' WHERE id = %s", (report_id,))
