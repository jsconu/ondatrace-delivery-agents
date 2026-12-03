"""DB helpers for the Meeting Agent: the consent gate, meeting records, attribution, and the tool the
attribution step gives the model. What a meeting transcript can turn into -- and the verbatim-quote
check every proposal must pass -- lives in evidence_extraction, shared with project evidence.
"""

from __future__ import annotations

from datetime import datetime

from psycopg.types.json import Jsonb

PROPOSED_BY = "meeting_agent"

SELECT_PROJECT_TOOL = {
    "name": "select_project",
    "description": (
        "State which candidate project this meeting belongs to. Use project_id null if none of them "
        "clearly fits -- a wrong guess is worse than no answer. Say 'high' only when the meeting "
        "content itself (not just a similar title) points at that project."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "project_id": {"type": ["string", "null"]},
            "confidence": {"type": "string", "enum": ["high", "low"]},
            "reason": {"type": "string"},
        },
        "required": ["project_id", "confidence", "reason"],
    },
}


def fetch_meeting_proposals(conn, org_id: str, meeting_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM state_change_proposals WHERE org_id = %s AND proposed_by = %s "
        "AND evidence_refs @> %s ORDER BY created_at",
        (org_id, PROPOSED_BY, Jsonb([{"meeting_id": meeting_id}])),
    ).fetchall()
    return [dict(r) for r in rows]


# --- consent gate --------------------------------------------------------------------------------

class MeetingAnalysisDisabledError(Exception):
    """The org's Owner has not turned meeting analysis on (or has since turned it off)."""


def is_meeting_analysis_enabled(conn, org_id: str) -> bool:
    row = conn.execute("SELECT meeting_analysis_enabled FROM orgs WHERE id = %s", (org_id,)).fetchone()
    return bool(row and row["meeting_analysis_enabled"])


def set_meeting_analysis_enabled(conn, org_id: str, enabled: bool) -> dict:
    """The only place the org flag is changed. Turning it OFF also discards every transcript still
    being held (waiting to be analyzed or attributed) -- opting out should remove the text, not just
    stop reading it. Proposals already produced are left alone: each carries only a short cited
    excerpt, and they are what a person reviews."""
    conn.execute("UPDATE orgs SET meeting_analysis_enabled = %s WHERE id = %s", (enabled, org_id))
    discarded = 0
    if not enabled:
        discarded = conn.execute(
            "UPDATE meeting_records SET status = 'dismissed', transcript_text = NULL "
            "WHERE org_id = %s AND status IN ('queued', 'needs_attribution')",
            (org_id,),
        ).rowcount
    return {"meeting_analysis_enabled": enabled, "transcripts_discarded": discarded}


# --- meeting records -----------------------------------------------------------------------------

def stage_meeting(
    conn, org_id: str, source: str, title: str, transcript_text: str, external_id: str | None = None,
    occurred_at: datetime | None = None, attendees: list[dict] | None = None,
    owner_user_id: str | None = None, source_url: str | None = None,
) -> str | None:
    """Idempotent on (org, source, external_id): re-pulling a meeting already staged returns None
    instead of creating a second record. Ingestion writes ONLY here -- it costs no LLM call. Refuses
    outright unless the org's Owner has opted in, so no transcript text is ever stored for an org
    that has not agreed to it."""
    if not is_meeting_analysis_enabled(conn, org_id):
        raise MeetingAnalysisDisabledError(org_id)
    row = conn.execute(
        "INSERT INTO meeting_records "
        "(org_id, source, external_id, title, occurred_at, attendees, transcript_text, owner_user_id, source_url) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (org_id, source, external_id) WHERE external_id IS NOT NULL DO NOTHING RETURNING id",
        (org_id, source, external_id, title, occurred_at, Jsonb(attendees or []), transcript_text, owner_user_id, source_url),
    ).fetchone()
    return str(row["id"]) if row is not None else None


def fetch_meeting(conn, org_id: str, meeting_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM meeting_records WHERE id = %s AND org_id = %s", (meeting_id, org_id)
    ).fetchone()
    return dict(row) if row else None


MAX_PROCESS_ATTEMPTS = 3


def fetch_queued_meetings(conn, org_id: str, limit: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM meeting_records WHERE org_id = %s AND status = 'queued' AND process_attempts < %s "
        "ORDER BY created_at LIMIT %s",
        (org_id, MAX_PROCESS_ATTEMPTS, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def record_failed_attempt(conn, meeting_id: str) -> None:
    conn.execute("UPDATE meeting_records SET process_attempts = process_attempts + 1 WHERE id = %s", (meeting_id,))


def fetch_meetings_needing_attribution(conn, org_id: str) -> list[dict]:
    """Deliberately omits transcript_text -- a review page needs the title, attendees and why it is
    stuck, never the raw words."""
    rows = conn.execute(
        "SELECT id, source, title, occurred_at, attendees, attribution_note, created_at "
        "FROM meeting_records WHERE org_id = %s AND status = 'needs_attribution' ORDER BY created_at",
        (org_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_attribution_projects(conn, org_id: str) -> list[dict]:
    """Finalized projects with their human-confirmed aliases, the shape attribution.py ranks."""
    rows = conn.execute(
        "SELECT p.id, p.project_name, COALESCE(jsonb_agg(pa.alias ORDER BY pa.alias) "
        "  FILTER (WHERE pa.id IS NOT NULL), '[]'::jsonb) AS aliases "
        "FROM projects p LEFT JOIN project_aliases pa ON pa.project_id = p.id "
        "WHERE p.org_id = %s AND p.status = 'finalized' GROUP BY p.id ORDER BY p.project_name",
        (org_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_stakeholders_by_project(conn, project_ids: list[str]) -> dict[str, list[dict]]:
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT project_id, name, contact_info FROM project_stakeholders WHERE project_id = ANY(%s)",
        (project_ids,),
    ).fetchall()
    out: dict[str, list[dict]] = {pid: [] for pid in project_ids}
    for r in rows:
        out[str(r["project_id"])].append(dict(r))
    return out


def set_attribution(conn, meeting_id: str, project_id: str, method: str, note: str) -> None:
    conn.execute(
        "UPDATE meeting_records SET project_id = %s, attribution_method = %s, attribution_note = %s, "
        "status = 'queued' WHERE id = %s",
        (project_id, method, note, meeting_id),
    )


def mark_needs_attribution(conn, meeting_id: str, note: str) -> None:
    conn.execute(
        "UPDATE meeting_records SET status = 'needs_attribution', attribution_note = %s WHERE id = %s",
        (note, meeting_id),
    )


def finish_meeting(conn, meeting_id: str, proposals_created: int) -> None:
    """The discard: status leaves the open states and the transcript text is nulled in the same
    statement. The table's CHECK constraint would reject the status change if the text were kept."""
    conn.execute(
        "UPDATE meeting_records SET status = 'processed', transcript_text = NULL, processed_at = now(), "
        "proposals_created = %s WHERE id = %s",
        (proposals_created, meeting_id),
    )


def dismiss_meeting(conn, org_id: str, meeting_id: str) -> dict:
    result = conn.execute(
        "UPDATE meeting_records SET status = 'dismissed', transcript_text = NULL "
        "WHERE id = %s AND org_id = %s AND status IN ('queued', 'needs_attribution')",
        (meeting_id, org_id),
    )
    return {"dismissed": result.rowcount > 0}


def attribute_meeting_by_human(conn, org_id: str, meeting_id: str, project_id: str, reviewed_by: str) -> dict:
    """A person picks the project for a meeting the cascade could not place. Re-queues it so the
    next processing run extracts against that project."""
    project = conn.execute(
        "SELECT id FROM projects WHERE id = %s AND org_id = %s", (project_id, org_id)
    ).fetchone()
    if project is None:
        return {"attributed": False, "error": "no such project in this org"}
    result = conn.execute(
        "UPDATE meeting_records SET project_id = %s, attribution_method = 'human', "
        "attribution_note = %s, status = 'queued' "
        "WHERE id = %s AND org_id = %s AND status = 'needs_attribution'",
        (project_id, f"chosen by {reviewed_by}", meeting_id, org_id),
    )
    return {"attributed": result.rowcount > 0}
