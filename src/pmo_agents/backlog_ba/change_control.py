"""Milestone-impact change control (PM-interview-calibrated, 2026-09-02): a Backlog/BA write that
touches an item linked to a COMMITTED milestone (a real target_date, not yet done) queues for
human approval instead of applying immediately -- "only if it touches a committed deliverable or
milestone," per the interview's literal bar. Deliberately independent of projects.operating_mode:
a stakeholder commitment matters whether or not the project has a dedicated PM, so this is a
separate, always-on gate, not a third operating_mode consequence.

Trigger breadth (confirmed with the user): scope-affecting changes only -- a brand-new item linked
to a committed milestone, or an existing item's linked_milestone_id or scope_fit changing where a
committed milestone is involved. A pure title/description/acceptance_criteria/effort_estimate edit
with no linked_milestone_id or scope_fit change never triggers this, even on an already
milestone-linked item.
"""

from __future__ import annotations

from psycopg.types.json import Jsonb

from pmo_agents.status_agent.rubric import DEFAULT_THRESHOLDS as STATUS_DEFAULTS


def _is_committed(milestone: dict | None) -> bool:
    if milestone is None or milestone.get("target_date") is None:
        return False
    done_statuses = STATUS_DEFAULTS.get("milestone_done_statuses", ["completed", "done"])
    return milestone.get("status") not in done_statuses


def fetch_milestone(conn, project_id: str, milestone_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, name, target_date, status FROM project_milestones "
        "WHERE id = %s AND project_id = %s",
        (milestone_id, project_id),
    ).fetchone()
    return dict(row) if row else None


def determine_milestone_impact(conn, project_id: str, existing_item: dict | None, tool_input: dict) -> dict | None:
    """Returns {"milestone_id", "milestone_name", "change_type"} or None.

    A brand-new item (existing_item is None): triggers only if tool_input sets
    linked_milestone_id to a committed milestone.

    An existing item: triggers only if this call changes linked_milestone_id or scope_fit relative
    to the item's current stored values. When it does, the committed milestone at stake is the NEW
    target if tool_input sets linked_milestone_id (forward-looking: what would now be on the hook);
    otherwise it's the item's EXISTING linked milestone (a scope_fit-only change on an already
    milestone-linked item still counts -- reassigning scope away from a committed milestone is
    exactly the kind of impact this gate exists for).
    """
    change_type = "new_item" if existing_item is None else "update"
    new_milestone_id = tool_input.get("linked_milestone_id")
    old_milestone_id = existing_item.get("linked_milestone_id") if existing_item else None

    if existing_item is not None:
        linked_milestone_touched = "linked_milestone_id" in tool_input and new_milestone_id != old_milestone_id
        scope_fit_touched = tool_input.get("scope_fit") != existing_item.get("scope_fit")
        if not (linked_milestone_touched or scope_fit_touched):
            return None

    candidate_id = new_milestone_id if new_milestone_id else old_milestone_id
    if candidate_id is None:
        return None

    milestone = fetch_milestone(conn, project_id, candidate_id)
    if _is_committed(milestone):
        return {"milestone_id": candidate_id, "milestone_name": milestone["name"], "change_type": change_type}

    # The new target (if any) isn't committed -- but an existing item being reassigned AWAY from a
    # different, still-committed milestone is itself an impact on that OLD milestone.
    if old_milestone_id and old_milestone_id != new_milestone_id:
        old_milestone = fetch_milestone(conn, project_id, old_milestone_id)
        if _is_committed(old_milestone):
            return {"milestone_id": old_milestone_id, "milestone_name": old_milestone["name"], "change_type": change_type}

    return None


def queue_milestone_change(conn, project_id: str, tool_input: dict, impact: dict) -> dict:
    rationale = tool_input.get("scope_fit_reasoning") or (
        f"Backlog/BA proposed a change touching committed milestone '{impact['milestone_name']}'."
    )
    row = conn.execute(
        "INSERT INTO milestone_change_requests (project_id, milestone_id, backlog_item_id, "
        "change_type, proposed_data, rationale) VALUES (%s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (backlog_item_id, milestone_id) WHERE status = 'pending' AND backlog_item_id IS NOT NULL "
        "DO NOTHING RETURNING id",
        (
            project_id, impact["milestone_id"], tool_input.get("backlog_item_id"),
            impact["change_type"], Jsonb(tool_input), rationale,
        ),
    ).fetchone()
    if row is None:
        return {"queued_for_approval": True, "already_pending": True, "milestone_name": impact["milestone_name"]}
    return {
        "queued_for_approval": True,
        "change_request_id": str(row["id"]),
        "milestone_name": impact["milestone_name"],
        "note": "This change touches a committed milestone and requires human approval before it takes effect.",
    }


def fetch_pending_milestone_changes(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT mcr.*, pm.name AS milestone_name, bi.title AS backlog_item_title "
        "FROM milestone_change_requests mcr "
        "JOIN project_milestones pm ON pm.id = mcr.milestone_id "
        "LEFT JOIN backlog_items bi ON bi.id = mcr.backlog_item_id "
        "WHERE mcr.project_id = %s AND mcr.status = 'pending' ORDER BY mcr.created_at DESC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_milestone_change_history(conn, project_id: str, limit: int = 50) -> list[dict]:
    rows = conn.execute(
        "SELECT mcr.*, pm.name AS milestone_name, bi.title AS backlog_item_title "
        "FROM milestone_change_requests mcr "
        "JOIN project_milestones pm ON pm.id = mcr.milestone_id "
        "LEFT JOIN backlog_items bi ON bi.id = mcr.backlog_item_id "
        "WHERE mcr.project_id = %s ORDER BY mcr.created_at DESC LIMIT %s",
        (project_id, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def apply_pending_milestone_change(conn, project_id: str, request_id: str, reviewed_by: str) -> dict:
    """Human approval action (webapp only, never the LLM loop). Replays the stored proposed_data
    through backlog_ba.tools._create_or_update_item(..., bypass_gate=True) -- reuses the exact
    same field-mapping/validation logic rather than duplicating it, so an approved change is
    written identically to how a normal (non-gated) call would have written it."""
    from pmo_agents.backlog_ba.tools import _create_or_update_item

    row = conn.execute(
        "SELECT * FROM milestone_change_requests WHERE id = %s AND project_id = %s AND status = 'pending'",
        (request_id, project_id),
    ).fetchone()
    if row is None:
        return {"applied": False, "error": "no pending change request found for this project"}

    result = _create_or_update_item(conn, project_id, dict(row["proposed_data"]), bypass_gate=True)
    if "error" in result:
        return {"applied": False, "error": result["error"]}

    conn.execute(
        "UPDATE milestone_change_requests SET status = 'approved', reviewed_by = %s, reviewed_at = now() "
        "WHERE id = %s",
        (reviewed_by, request_id),
    )
    return {"applied": True, "backlog_item_id": result.get("backlog_item_id")}


def reject_pending_milestone_change(conn, project_id: str, request_id: str, reviewed_by: str) -> dict:
    result = conn.execute(
        "UPDATE milestone_change_requests SET status = 'rejected', reviewed_by = %s, reviewed_at = now() "
        "WHERE id = %s AND project_id = %s AND status = 'pending'",
        (reviewed_by, request_id, project_id),
    )
    return {"rejected": result.rowcount > 0}
