"""Page feedback -- submitted from the footer widget on any page, reviewed by an operator."""

from __future__ import annotations


def create_page_feedback(conn, user_id: str, user_email: str, page_path: str, message: str) -> str:
    row = conn.execute(
        "INSERT INTO page_feedback (user_id, user_email, page_path, message) "
        "VALUES (%s, %s, %s, %s) RETURNING id",
        (user_id, user_email, page_path, message),
    ).fetchone()
    return str(row["id"])


def list_page_feedback(conn, status: str | None = None) -> list[dict]:
    if status:
        rows = conn.execute(
            "SELECT * FROM page_feedback WHERE status = %s ORDER BY created_at DESC", (status,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM page_feedback ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def mark_feedback_reviewed(conn, feedback_id: str) -> dict:
    row = conn.execute(
        "UPDATE page_feedback SET status = 'reviewed' WHERE id = %s RETURNING id", (feedback_id,)
    ).fetchone()
    return {"updated": row is not None}
