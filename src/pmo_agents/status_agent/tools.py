"""Claude tool-use definitions and dispatch for Status Agent's tools.

Context is threaded through dispatch via a StatusRunContext (see agent.py) rather than bare
org_id/project_id, since this agent needs to carry the already-computed rubric/change results
across the whole run. `save_status_report`'s input schema only accepts narrative_summary and
additional_accomplishments -- never overall_status/blockers/etc. -- dispatch fills those in from
the context directly, so the model architecturally cannot set the classification.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from psycopg.types.json import Jsonb

TOOL_DEFINITIONS = [
    {
        "name": "get_project_state",
        "description": "Read the project's charter, tasks, milestones, and already-computed status classification for this run.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_comms_since",
        "description": "Read comms_log entries (messages, meeting notes, ticket comments) since the prior status report.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_prior_status",
        "description": "Read the most recent prior status report for this project, if one exists.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "save_status_report",
        "description": (
            "Save this run's status report. The classification (overall_status, confidence, "
            "blockers, stale_items, milestone_status) is already computed and is NOT settable "
            "here -- only the narrative synthesis."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "narrative_summary": {"type": "string", "description": "2-4 sentence human-readable synthesis."},
                "additional_accomplishments": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Qualitative accomplishments visible in comms but not attributable to a specific task/milestone.",
                },
            },
            "required": ["narrative_summary"],
        },
    },
    {
        "name": "flag_for_orchestrator",
        "description": "Flag this project for orchestrator/human attention beyond the automatic off_track escalation, with a reason.",
        "input_schema": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
        },
    },
]


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    return str(o)


def _jsonb(value) -> Jsonb:
    # Write-path guard: rubric.py/changes.py output dicts containing raw date objects
    # (target_date, first_seen_at) -- json.dumps can't serialize those directly.
    return Jsonb(value, dumps=lambda v: json.dumps(v, default=_json_default))


def fetch_tasks(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, title, owner, status, due_date, planned_start_date, created_at, updated_at "
        "FROM tasks WHERE project_id = %s AND missing_from_source_at IS NULL",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_milestones(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, name, target_date, owner, status FROM project_milestones WHERE project_id = %s",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_task_updates_by_task(conn, project_id: str) -> dict:
    """Includes update_text (not just created_at) since Risk Agent's technical-debt language scan
    reuses this function directly and needs the actual comment text; Status Agent's own rubric
    only ever reads ["created_at"], so the extra field is harmless there."""
    rows = conn.execute(
        "SELECT tu.task_id, tu.created_at, tu.update_text FROM task_updates tu "
        "JOIN tasks t ON t.id = tu.task_id WHERE t.project_id = %s",
        (project_id,),
    ).fetchall()
    by_task: dict = {}
    for row in rows:
        by_task.setdefault(str(row["task_id"]), []).append(
            {"created_at": row["created_at"], "update_text": row["update_text"]}
        )
    return by_task


def fetch_prior_status(conn, project_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM status_reports WHERE project_id = %s ORDER BY created_at DESC LIMIT 1",
        (project_id,),
    ).fetchone()
    return dict(row) if row else None


def fetch_status_history(conn, project_id: str) -> list[dict]:
    """Every status_reports row, oldest first -- fetch_prior_status stays latest-only for every
    existing caller; this is purely additive (Phase 34, for the closing retrospective's full
    project-history synthesis)."""
    rows = conn.execute(
        "SELECT * FROM status_reports WHERE project_id = %s ORDER BY created_at ASC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_charter(conn, project_id: str) -> dict:
    row = conn.execute(
        "SELECT id, org_id, project_name, objectives, success_criteria FROM projects WHERE id = %s",
        (project_id,),
    ).fetchone()
    return dict(row) if row else {}


def _get_comms_since(conn, project_id: str, prior_report: dict | None) -> dict:
    if prior_report and prior_report.get("created_at"):
        rows = conn.execute(
            "SELECT source, author, body, created_at FROM comms_log "
            "WHERE project_id = %s AND source_state = 'current' AND created_at > %s ORDER BY created_at",
            (project_id, prior_report["created_at"]),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT source, author, body, created_at FROM comms_log "
            "WHERE project_id = %s AND source_state = 'current' ORDER BY created_at",
            (project_id,),
        ).fetchall()
    return {"comms": [dict(row) for row in rows]}


def save_status_report(conn, ctx, tool_input: dict) -> dict:
    if ctx.saved:
        return {"error": "status report already saved this run"}

    narrative_summary = tool_input["narrative_summary"]
    additional_accomplishments = tool_input.get("additional_accomplishments", [])
    accomplishments = ctx.changes_result.accomplishments + [
        {"source": "comms", "description": a} for a in additional_accomplishments
    ]

    row = conn.execute(
        "INSERT INTO status_reports (project_id, overall_status, milestone_status, "
        "accomplishments, blockers, stale_items, status_citations, narrative_summary, "
        "confidence) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            ctx.project_id,
            ctx.rubric_result.overall_status,
            _jsonb(ctx.changes_result.milestone_status),
            _jsonb(accomplishments),
            _jsonb(ctx.changes_result.blockers),
            _jsonb(ctx.rubric_result.stale_items),
            _jsonb(ctx.rubric_result.status_citations),
            narrative_summary,
            ctx.rubric_result.confidence,
        ),
    ).fetchone()
    ctx.saved = True
    ctx.status_report_id = str(row["id"])
    return {"saved": True, "status_report_id": ctx.status_report_id}


def save_fallback_report(conn, ctx, narrative_summary: str) -> dict:
    """Deterministic-only save used when the LLM loop ends without the model calling
    save_status_report -- guarantees exactly one status_reports row per run regardless of model
    behavior."""
    if ctx.saved:
        return {"error": "status report already saved this run"}

    row = conn.execute(
        "INSERT INTO status_reports (project_id, overall_status, milestone_status, "
        "accomplishments, blockers, stale_items, status_citations, narrative_summary, "
        "confidence) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            ctx.project_id,
            ctx.rubric_result.overall_status,
            _jsonb(ctx.changes_result.milestone_status),
            _jsonb(ctx.changes_result.accomplishments),
            _jsonb(ctx.changes_result.blockers),
            _jsonb(ctx.rubric_result.stale_items),
            _jsonb(ctx.rubric_result.status_citations),
            narrative_summary,
            ctx.rubric_result.confidence,
        ),
    ).fetchone()
    ctx.saved = True
    ctx.status_report_id = str(row["id"])
    return {"saved": True, "status_report_id": ctx.status_report_id}


def log_orchestrator_escalation(conn, org_id: str, project_id: str, reason: str, auto: bool) -> None:
    conn.execute(
        "INSERT INTO orchestration_log (org_id, event_type, routing_decision) "
        "VALUES (%s, 'status_escalation', %s)",
        (
            org_id,
            _jsonb({"project_id": project_id, "reason": reason, "auto": auto}),
        ),
    )


def dispatch_tool_call(conn, ctx, tool_name: str, tool_input: dict) -> dict:
    if tool_name == "get_project_state":
        return {
            "charter": ctx.charter,
            "overall_status": ctx.rubric_result.overall_status,
            "confidence": ctx.rubric_result.confidence,
            "status_citations": ctx.rubric_result.status_citations,
            "stale_items": ctx.rubric_result.stale_items,
            "blockers": ctx.changes_result.blockers,
            "milestone_status": ctx.changes_result.milestone_status,
            "accomplishments": ctx.changes_result.accomplishments,
        }
    if tool_name == "get_comms_since":
        return _get_comms_since(conn, ctx.project_id, ctx.prior_report)
    if tool_name == "get_prior_status":
        return {"prior_status": ctx.prior_report}
    if tool_name == "save_status_report":
        return save_status_report(conn, ctx, tool_input)
    if tool_name == "flag_for_orchestrator":
        log_orchestrator_escalation(conn, ctx.org_id, ctx.project_id, tool_input["reason"], auto=False)
        return {"flagged": True}
    raise ValueError(f"unknown tool: {tool_name}")
