"""Where each schedule line came from (migration 066, task_sources).

Every path that writes a task records its source here: a connector sync (Jira), a file import, a
person adding it in Ondatrace, or the email or meeting behind an accepted change. A line can have
several sources; recording the same one again only refreshes when it was last seen and which fields
it supplied.

Reading applies source_access.py: a source that is one person's connected email or calendar shows
only as "a person's email" to anyone else, the same rule the attention pages use.
"""

from __future__ import annotations

import json

from pmo_agents.source_access import can_see, message_readers
from pmo_agents.provenance import source_url

# How each source kind reads on the schedule.
_SOURCE_NAMES = {
    "ondatrace": "Ondatrace", "file_import": "File import", "jira": "Jira", "azure_devops": "Azure DevOps",
    "smartsheet": "Smartsheet", "monday": "Monday", "ms_project": "MS Project", "asana": "Asana",
    "outlook_email": "Outlook email", "google_email": "Gmail", "gmail": "Gmail", "email": "Email",
    "meeting_transcript": "Meeting", "teams_transcript": "Teams meeting", "zoom": "Zoom",
    "google_calendar": "Google Calendar", "outlook_calendar": "Outlook calendar", "calendar": "Calendar",
    "slack": "Slack", "chat": "Chat", "fake_ppm": "Demo plan", "jira_cloud_ppm": "Jira", "manual": "Pasted by a person",
    "kantata": "Kantata", "kantata_signal": "Kantata", "smartsheet_signal": "Smartsheet",
    "teams_signal": "Teams", "salesforce_signal": "Salesforce", "slack_signal": "Slack", "fake_comms": "Sample chat",
    "salesforce": "Salesforce",
}


def source_name(source: str | None) -> str:
    if not source:
        return "Unknown source"
    return _SOURCE_NAMES.get(source, source.replace("_", " ").capitalize())


def record_task_source(
    conn, task_id: str, source: str, label: str, *, external_source: str | None = None,
    external_id: str | None = None, inbox_message_id: str | None = None, url: str | None = None,
    fields: list[str] | None = None, observed_values: dict | None = None,
) -> None:
    """Record (or refresh) one source of a task. The same source seen again merges its fields and
    updates observed_at; it never duplicates."""
    key = external_id or (str(inbox_message_id) if inbox_message_id else None) or label
    conn.execute(
        """
        INSERT INTO task_sources (task_id, source, source_key, label, external_source, external_id,
                                  inbox_message_id, source_message_id, url, fields, observed_values)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)
        ON CONFLICT (task_id, source, source_key) DO UPDATE SET
          label = EXCLUDED.label,
          source_message_id = COALESCE(task_sources.source_message_id, EXCLUDED.source_message_id),
          url = COALESCE(EXCLUDED.url, task_sources.url),
          fields = (SELECT COALESCE(jsonb_agg(DISTINCT f), '[]'::jsonb)
                    FROM jsonb_array_elements(task_sources.fields || EXCLUDED.fields) f),
          observed_values = task_sources.observed_values || EXCLUDED.observed_values,
          observed_at = now()
        """,
        (task_id, source, key, label, external_source, external_id, inbox_message_id, inbox_message_id, source_url(url),
         json.dumps(sorted(set(fields or []))), json.dumps(observed_values or {}, default=str)),
    )


def record_message_sources(conn, org_id: str, task_id: str, evidence_refs, fields: list[str]) -> int:
    """Record the stored messages a change cited (an accepted proposal's evidence_refs) as sources of
    the task it changed. Refs without a message id (a pasted excerpt) are skipped. Returns the count."""
    ids = [str(r.get("message_id") or r["inbox_message_id"]) for r in (evidence_refs or [])
           if isinstance(r, dict) and (r.get("message_id") or r.get("inbox_message_id"))]
    if not ids:
        return 0
    rows = conn.execute(
        "SELECT id, source, author, source_url FROM inbox_messages WHERE org_id = %s AND id = ANY(%s::uuid[])",
        (org_id, ids),
    ).fetchall()
    for m in rows:
        record_task_source(
            conn, task_id, m["source"] or "email", (m["author"] or "").strip() or source_name(m["source"]),
            inbox_message_id=str(m["id"]), fields=fields, url=m["source_url"],
        )
    return len(rows)


def fetch_task_sources(conn, org_id: str, task_ids: list[str], viewer_user_id: str | None) -> dict[str, list[dict]]:
    """task id -> its sources, oldest first, ready to show:
    {"source", "name", "label", "restricted", "fields", "url"}. A personal message the viewer can't
    read keeps its kind ("Gmail") but not who or what it was."""
    if not task_ids:
        return {}
    rows = conn.execute(
        "SELECT ts.task_id, ts.source, ts.label, COALESCE(ts.source_message_id, ts.inbox_message_id) AS message_id, ts.url, ts.fields "
        "FROM task_sources ts JOIN tasks t ON t.id = ts.task_id JOIN projects p ON p.id = t.project_id "
        "WHERE p.org_id = %s AND ts.task_id = ANY(%s::uuid[]) ORDER BY ts.first_seen_at, ts.source, ts.label",
        (org_id, task_ids),
    ).fetchall()
    message_ids = [str(r["message_id"]) for r in rows if r["message_id"]]
    audiences = message_readers(conn, org_id, message_ids)
    out: dict[str, list[dict]] = {}
    for r in rows:
        restricted = bool(r["message_id"]) and not can_see(audiences.get(str(r["message_id"]), frozenset()), viewer_user_id)
        out.setdefault(str(r["task_id"]), []).append({
            "source": r["source"],
            "name": source_name(r["source"]),
            "label": None if restricted else r["label"],
            "restricted": restricted,
            "fields": list(r["fields"] or []),
            "url": None if restricted else r["url"],
        })
    return out
