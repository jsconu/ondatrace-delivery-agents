"""Claude tool-use definitions and DB-facing helpers for the Work Signal Agent (project_signal_agent) -- a single
flag_project_signal tool, no multi-step tool loop needed (each inbox message gets one independent
classification call, unlike every other agent's bounded back-and-forth loop).
"""

from __future__ import annotations

# A message whose classification has failed this many scans (while other messages in the same scan
# succeeded) is left alone from then on. Without this, a message that always fails would be retried,
# and billed, on every scan forever.
MAX_SCAN_ATTEMPTS = 3

TOOL_DEFINITIONS = [
    {
        "name": "flag_project_signal",
        "description": (
            "Call this when the message is evidence that substantial coordinated work exists -- "
            "a new request, or work already underway shown through a status update, blocker, date "
            "risk, dependency or decision request. Not for chatter, notices, or a single small "
            "standalone task. Never invent details the message doesn't actually contain."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "suggested_name": {
                    "type": "string",
                    "description": (
                        "The initiative's own short name as the message refers to it (e.g. \"Ledger Move\"), "
                        "not a description of this message."
                    ),
                },
                "rationale": {
                    "type": "string",
                    "description": (
                        "1-2 sentences on what work appears to exist, quoting or closely "
                        "paraphrasing the message."
                    ),
                },
            },
            "required": ["suggested_name", "rationale"],
        },
    },
]


def fetch_unreviewed_inbox_messages(conn, org_id: str, limit: int) -> list[dict]:
    rows = conn.execute(
        "SELECT id, source, author, body, occurred_at, is_personal, owner_user_id FROM inbox_messages "
        "WHERE org_id = %s AND source_state = 'current' AND access_mode <> 'revoked' "
        "AND (NOT is_personal OR EXISTS (SELECT 1 FROM user_orgs uo WHERE uo.org_id = inbox_messages.org_id "
        "AND uo.user_id = inbox_messages.owner_user_id)) "
        "AND status = 'new' AND scan_attempts < %s ORDER BY created_at ASC LIMIT %s",
        (org_id, MAX_SCAN_ATTEMPTS, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_reusable_classification(
    conn, org_id: str, message: dict, classification_version: str,
) -> dict | None:
    """Return a prior classification for the exact same classifier input, if one is still usable.

    The signal classifier deliberately sees only source, author and body. Reusing an exact prior
    answer therefore changes neither its information nor its intended judgment, while avoiding a
    paid model call. Personal evidence is reused only for the same owner; revoked/superseded/deleted
    evidence is never a cache source.
    """
    prior = conn.execute(
        """SELECT id FROM inbox_messages
           WHERE org_id=%s AND id<>%s AND status='reviewed'
             AND source_state='current' AND access_mode<>'revoked'
             AND signal_classification_version=%s
             AND source IS NOT DISTINCT FROM %s
             AND author IS NOT DISTINCT FROM %s
             AND md5(body)=md5(%s)
             AND body=%s
             AND is_personal=%s
             AND (
               NOT is_personal
               OR owner_user_id IS NOT DISTINCT FROM %s::uuid
             )
           ORDER BY created_at DESC,id DESC LIMIT 1""",
        (
            org_id, message['id'], classification_version,
            message.get('source'), message.get('author'),
            message.get('body'), message.get('body'),
            bool(message.get('is_personal')), message.get('owner_user_id'),
        ),
    ).fetchone()
    if prior is None:
        return None
    suggestions = [
        {'suggested_name': r['suggested_name'], 'rationale': r['rationale']}
        for r in conn.execute(
            """SELECT suggested_name,rationale FROM project_suggestions
               WHERE org_id=%s AND inbox_message_id=%s
               ORDER BY suggested_name,rationale""",
            (org_id, prior['id']),
        ).fetchall()
    ]
    return {'suggestions': suggestions}


def record_failed_scan_attempts(conn, message_ids: list[str]) -> None:
    conn.execute(
        "UPDATE inbox_messages SET scan_attempts = scan_attempts + 1 WHERE id = ANY(%s::uuid[])", (message_ids,)
    )


def mark_inbox_message_reviewed(conn, message_id: str, classification_version: str) -> None:
    conn.execute(
        "UPDATE inbox_messages SET status = 'reviewed', signal_classification_version = %s WHERE id = %s",
        (classification_version, message_id),
    )


def create_project_suggestion(
    conn, org_id: str, inbox_message_id: str, suggested_name: str, rationale: str,
) -> str:
    row = conn.execute(
        "INSERT INTO project_suggestions (org_id, inbox_message_id, suggested_name, rationale, status) "
        "VALUES (%s, %s, %s, %s, 'open') RETURNING id",
        (org_id, inbox_message_id, suggested_name, rationale),
    ).fetchone()
    return str(row["id"])
