"""Claude tool-use definitions and dispatch for Risk Agent's tools.

`upsert_risk`'s input schema only accepts `{risk_key, suggested_action}` -- severity/category/
evidence/still_open always come from the pre-computed candidate in RiskRunContext, never from the
model, so a reworded description across runs can't create duplicate rows (same guarantee as
Status Agent's narrow `save_status_report` schema).
"""

from __future__ import annotations

import json
from datetime import date, datetime

from psycopg.types.json import Jsonb

from pmo_agents.risk_lifecycle import record_risk_event

TOOL_DEFINITIONS = [
    {
        "name": "get_dependency_graph",
        "description": "Read this project's tasks and their dependency edges.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_status_context",
        "description": "Read the latest Status Agent output for this project.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "scan_comms_for_risk_language",
        "description": "Read comms_log entries since an optional timestamp, for grounding suggested_action text.",
        "input_schema": {
            "type": "object",
            "properties": {"since_timestamp": {"type": ["string", "null"], "description": "ISO timestamp, optional."}},
        },
    },
    {
        "name": "get_known_risks",
        "description": "Read the charter's already-accepted known_risks.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "upsert_risk",
        "description": (
            "Record this run's assessment of an already-detected risk OR issue candidate, "
            "referenced by risk_key (the same key shown for either kind of candidate in your "
            "initial context). Severity/category/evidence are already computed and NOT settable "
            "here -- only a non-binding suggested_action."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "risk_key": {"type": "string"},
                "suggested_action": {"type": ["string", "null"]},
            },
            "required": ["risk_key"],
        },
    },
    {
        "name": "flag_for_orchestrator",
        "description": "Flag this project for orchestrator/human attention with a reason, for something the heuristics didn't catch.",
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
    return Jsonb(value, dumps=lambda v: json.dumps(v, default=_json_default))


def fetch_tasks(conn, project_id: str) -> list[dict]:
    """LEFT JOINs backlog_items to pull customer_facing through the existing
    tasks.backlog_item_id FK -- an ad-hoc/connector-synced task with no backlog origin correctly
    defaults to false (COALESCE), same conservative-default pattern used elsewhere in this
    codebase for unmapped/unknown data."""
    rows = conn.execute(
        "SELECT t.id, t.title, t.owner, t.status, t.due_date, t.planned_start_date, "
        "t.created_at, t.updated_at, t.reopened_count, t.backlog_item_id, "
        "COALESCE(bi.customer_facing, false) AS customer_facing "
        "FROM tasks t LEFT JOIN backlog_items bi ON bi.id = t.backlog_item_id "
        # A task deleted or moved in its source (migration 107) is no longer evidence of anything.
        "WHERE t.project_id = %s AND t.missing_from_source_at IS NULL",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_dependencies(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT td.task_id, td.depends_on_task_id FROM task_dependencies td "
        "JOIN tasks t ON t.id = td.task_id WHERE t.project_id = %s",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_charter(conn, project_id: str) -> dict:
    row = conn.execute(
        "SELECT id, org_id, project_name, scope_in, known_risks FROM projects WHERE id = %s",
        (project_id,),
    ).fetchone()
    return dict(row) if row else {}


def fetch_comms(conn, project_id: str, since: datetime | None = None) -> list[dict]:
    if since is not None:
        rows = conn.execute(
            "SELECT source, author, body, created_at FROM comms_log "
            "WHERE project_id = %s AND source_state = 'current' AND created_at > %s ORDER BY created_at",
            (project_id, since),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT source, author, body, created_at FROM comms_log "
            "WHERE project_id = %s AND source_state = 'current' ORDER BY created_at",
            (project_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def fetch_existing_risk_keys(conn, project_id: str) -> set[str]:
    rows = conn.execute(
        "SELECT risk_key FROM risk_register WHERE project_id = %s", (project_id,)
    ).fetchall()
    return {row["risk_key"] for row in rows}


def fetch_open_severities(conn, project_id: str) -> dict[str, str]:
    """{key: severity} of every currently open risk and issue, for telling a candidate the last scan
    already wrote from one that is new, reopened, or has changed severity. Risk and issue keys are
    prefixed by detector so they cannot collide."""
    open_rows = conn.execute(
        "SELECT risk_key AS k, severity FROM risk_register WHERE project_id = %s AND still_open "
        "UNION ALL SELECT issue_key AS k, severity FROM issue_log WHERE project_id = %s AND status = 'open'",
        (project_id, project_id),
    ).fetchall()
    return {r["k"]: r["severity"] for r in open_rows}


def fetch_existing_issue_keys(conn, project_id: str) -> set[str]:
    rows = conn.execute(
        "SELECT issue_key FROM issue_log WHERE project_id = %s", (project_id,)
    ).fetchall()
    return {row["issue_key"] for row in rows}


def fetch_first_detected_dates(conn, project_id: str) -> dict:
    """risk_key -> first_detected_date for this project's existing risk_register rows. Feeds
    rubric.detect_ownerless_tasks_fallback's 2nd-tier age computation, reusing the existing
    upsert-preserving-first_detected_date guarantee instead of inventing a second mechanism."""
    rows = conn.execute(
        "SELECT risk_key, first_detected_date FROM risk_register WHERE project_id = %s", (project_id,)
    ).fetchall()
    return {row["risk_key"]: row["first_detected_date"] for row in rows}


def upsert_risk_from_candidate(conn, project_id: str, risk_key: str, candidate: dict, suggested_action: str | None) -> str:
    before = conn.execute(
        "SELECT id,lifecycle_status,severity FROM risk_register WHERE project_id=%s AND risk_key=%s",
        (project_id, risk_key),
    ).fetchone()
    row = conn.execute(
        "INSERT INTO risk_register (project_id, risk_key, risk_description, category, severity, "
        "evidence, first_detected_date, still_open, suggested_action, customer_facing, "
        "lifecycle_status, last_observed_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, CURRENT_DATE, true, %s, %s, 'active', now()) "
        "ON CONFLICT (project_id, risk_key) DO UPDATE SET "
        "risk_description = EXCLUDED.risk_description, category = EXCLUDED.category, "
        "severity = EXCLUDED.severity, evidence = EXCLUDED.evidence, still_open = true, "
        "lifecycle_status = 'active', last_observed_at = now(), "
        "suggested_action = COALESCE(EXCLUDED.suggested_action, risk_register.suggested_action), "
        "customer_facing = EXCLUDED.customer_facing "
        "RETURNING id,severity,evidence",
        (
            project_id, risk_key, candidate["risk_description"], candidate["category"],
            candidate["severity"], _jsonb(candidate["evidence"]), suggested_action,
            candidate.get("customer_facing", False),
        ),
    ).fetchone()
    risk_id = str(row["id"])
    if before is None:
        record_risk_event(
            conn, project_id, risk_id, risk_key, 'opened',
            severity=row['severity'], evidence=row['evidence'],
        )
    elif before['lifecycle_status'] in ('resolved', 'dismissed'):
        record_risk_event(
            conn, project_id, risk_id, risk_key, 'reopened',
            severity=row['severity'], evidence=row['evidence'],
        )
    elif before['lifecycle_status'] == 'needs_confirmation':
        record_risk_event(
            conn, project_id, risk_id, risk_key, 'reobserved',
            severity=row['severity'], evidence=row['evidence'],
        )
    if before is not None and before['severity'] != row['severity']:
        record_risk_event(
            conn, project_id, risk_id, risk_key, 'severity_changed',
            severity=row['severity'], evidence=row['evidence'],
        )
    return risk_id


# Risks and issues opened by accepting a state_change_proposal (state_change_execution.py) are keyed
# with this prefix. No detector produces them, so a detector not seeing them says nothing about them.
PROPOSAL_KEY_PREFIX = "proposal:"


def close_stale_risks(conn, project_id: str, detected_keys: set[str]) -> int:
    """Legacy name retained for callers: detector silence now requests confirmation, never closes.

    A condition disappearing from one scan is evidence that the detector no longer observes it,
    not evidence that the underlying risk was resolved. Keep still_open=true and move active risks
    to needs_confirmation until explicit resolution evidence is reviewed. Rows keyed
    PROPOSAL_KEY_PREFIX were never detector-observed, so they are left alone.
    """
    keys_list = list(detected_keys) if detected_keys else [""]
    rows = conn.execute(
        "UPDATE risk_register SET lifecycle_status = 'needs_confirmation' "
        "WHERE project_id = %s AND still_open = true AND lifecycle_status = 'active' "
        "AND risk_key != ALL(%s) AND risk_key NOT LIKE %s "
        "RETURNING id,risk_key,severity,evidence",
        (project_id, keys_list, PROPOSAL_KEY_PREFIX + "%"),
    ).fetchall()
    for row in rows:
        record_risk_event(
            conn, project_id, str(row['id']), row['risk_key'], 'needs_confirmation',
            severity=row['severity'], evidence=row['evidence'],
        )
    return len(rows)


def upsert_issue_from_candidate(conn, project_id: str, issue_key: str, candidate: dict, suggested_action: str | None) -> str:
    """Mirrors upsert_risk_from_candidate exactly, mapped onto issue_log's column names
    (risk_key->issue_key, risk_description->issue_description, still_open->status). Candidate
    dicts still carry the risk_key/risk_description keys internally -- rubric.py's detector
    functions never changed shape, only which table their output is routed to (see agent.py). A
    resolved/wont_fix issue that gets re-detected has its status forced back to 'open' here, same
    as still_open=true on every risk_register re-detection -- resolved_at/resolved_by/
    resolution_notes are deliberately NOT in the SET clause, so they survive a reopen as a
    historical "last resolution" trace rather than being cleared."""
    row = conn.execute(
        "INSERT INTO issue_log (project_id, issue_key, issue_description, category, severity, "
        "evidence, first_detected_date, status, suggested_action, customer_facing) "
        "VALUES (%s, %s, %s, %s, %s, %s, CURRENT_DATE, 'open', %s, %s) "
        "ON CONFLICT (project_id, issue_key) DO UPDATE SET "
        "issue_description = EXCLUDED.issue_description, category = EXCLUDED.category, "
        "severity = EXCLUDED.severity, evidence = EXCLUDED.evidence, status = 'open', "
        "suggested_action = COALESCE(EXCLUDED.suggested_action, issue_log.suggested_action), "
        "customer_facing = EXCLUDED.customer_facing "
        "RETURNING id",
        (
            project_id, issue_key, candidate["risk_description"], candidate["category"],
            candidate["severity"], _jsonb(candidate["evidence"]), suggested_action,
            candidate.get("customer_facing", False),
        ),
    ).fetchone()
    return str(row["id"])


def close_stale_issues(conn, project_id: str, detected_keys: set[str]) -> int:
    """Mirrors close_stale_risks: only ever touches currently-'open' rows, so a human's 'wont_fix'
    decision is never silently overwritten just because the underlying condition stopped firing.
    Issues keyed PROPOSAL_KEY_PREFIX came from a person accepting evidence, not a detector, so they
    are never auto-resolved here."""
    keys_list = list(detected_keys) if detected_keys else [""]
    result = conn.execute(
        "UPDATE issue_log SET status = 'resolved' "
        "WHERE project_id = %s AND status = 'open' AND issue_key != ALL(%s) AND issue_key NOT LIKE %s",
        (project_id, keys_list, PROPOSAL_KEY_PREFIX + "%"),
    )
    return result.rowcount


def resolve_issue(conn, project_id: str, issue_id: str, resolved_by: str, resolution_notes: str | None = None) -> dict:
    """A pure human action -- never called by the LLM tool loop, mirrors
    accept_deliverable/mark_draft_approved's shape exactly."""
    row = conn.execute(
        "UPDATE issue_log SET status = 'resolved', resolved_at = now(), resolved_by = %s, "
        "resolution_notes = %s WHERE id = %s AND project_id = %s RETURNING id",
        (resolved_by, resolution_notes, issue_id, project_id),
    ).fetchone()
    return {"resolved": row is not None}


def mark_issue_wont_fix(conn, project_id: str, issue_id: str, resolved_by: str, resolution_notes: str | None = None) -> dict:
    row = conn.execute(
        "UPDATE issue_log SET status = 'wont_fix', resolved_at = now(), resolved_by = %s, "
        "resolution_notes = %s WHERE id = %s AND project_id = %s RETURNING id",
        (resolved_by, resolution_notes, issue_id, project_id),
    ).fetchone()
    return {"marked_wont_fix": row is not None}



MITIGATION_STATUSES = ('not_planned', 'planned', 'in_progress', 'blocked', 'complete')


def _set_mitigation(conn, *, project_id: str, entity_type: str, entity_id: str,
                    owner: str | None, plan: str | None, status: str, changed_by: str) -> dict:
    """Human-maintained mitigation; detector/model paths never call this helper."""
    if entity_type not in ('risk', 'issue'):
        raise ValueError('invalid mitigation entity type')
    if status not in MITIGATION_STATUSES:
        raise ValueError('invalid mitigation status')
    changed_by = (changed_by or '').strip()
    if not changed_by:
        raise ValueError('changed_by is required')
    owner = (owner or '').strip() or None
    plan = (plan or '').strip() or None
    if status != 'not_planned' and not plan:
        raise ValueError('a mitigation plan is required once mitigation is planned')
    table = 'risk_register' if entity_type == 'risk' else 'issue_log'
    row = conn.execute(
        f"""SELECT e.id, p.org_id FROM {table} e
            JOIN projects p ON p.id = e.project_id
            WHERE e.id = %s AND e.project_id = %s FOR UPDATE""",
        (entity_id, project_id),
    ).fetchone()
    if row is None:
        return {'updated': False}
    with conn.transaction():
        conn.execute(
            f"""UPDATE {table}
                SET mitigation_owner = %s, mitigation_plan = %s, mitigation_status = %s,
                    mitigation_updated_at = now()
                WHERE id = %s AND project_id = %s""",
            (owner, plan, status, entity_id, project_id),
        )
        conn.execute(
            """INSERT INTO risk_issue_mitigation_history
               (org_id, project_id, entity_type, entity_id, mitigation_owner, mitigation_plan,
                mitigation_status, changed_by, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp())""",
            (row['org_id'], project_id, entity_type, entity_id, owner, plan, status, changed_by),
        )
    return {'updated': True}


def set_risk_mitigation(conn, project_id: str, risk_id: str, *, owner: str | None,
                        plan: str | None, status: str, changed_by: str) -> dict:
    return _set_mitigation(
        conn, project_id=project_id, entity_type='risk', entity_id=risk_id,
        owner=owner, plan=plan, status=status, changed_by=changed_by,
    )


def set_issue_mitigation(conn, project_id: str, issue_id: str, *, owner: str | None,
                         plan: str | None, status: str, changed_by: str) -> dict:
    return _set_mitigation(
        conn, project_id=project_id, entity_type='issue', entity_id=issue_id,
        owner=owner, plan=plan, status=status, changed_by=changed_by,
    )


def fetch_mitigation_history(conn, project_id: str, entity_type: str, entity_id: str) -> list[dict]:
    if entity_type not in ('risk', 'issue'):
        return []
    rows = conn.execute(
        """SELECT * FROM risk_issue_mitigation_history
           WHERE project_id = %s AND entity_type = %s AND entity_id = %s
           ORDER BY created_at DESC, id DESC""",
        (project_id, entity_type, entity_id),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_open_issues(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM issue_log WHERE project_id = %s AND status = 'open' ORDER BY first_detected_date",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_risk_history(conn, project_id: str) -> list[dict]:
    """Every risk_register row regardless of still_open -- for the closing retrospective (Phase
    34), which needs the full history of what was faced, not just what's currently open."""
    rows = conn.execute(
        "SELECT * FROM risk_register WHERE project_id = %s ORDER BY first_detected_date ASC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_issue_history(conn, project_id: str) -> list[dict]:
    """Every issue_log row regardless of status (open/resolved/wont_fix) -- same rationale as
    fetch_risk_history."""
    rows = conn.execute(
        "SELECT * FROM issue_log WHERE project_id = %s ORDER BY first_detected_date ASC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def log_orchestrator_escalation(conn, org_id: str, project_id: str, reason: str, auto: bool) -> None:
    conn.execute(
        "INSERT INTO orchestration_log (org_id, event_type, routing_decision) "
        "VALUES (%s, 'risk_escalation', %s)",
        (org_id, _jsonb({"project_id": project_id, "reason": reason, "auto": auto})),
    )


def dispatch_tool_call(conn, ctx, tool_name: str, tool_input: dict) -> dict:
    if tool_name == "get_dependency_graph":
        return {"tasks": ctx.tasks, "dependencies": ctx.dependencies}
    if tool_name == "get_status_context":
        return {"status_context": ctx.status_context}
    if tool_name == "scan_comms_for_risk_language":
        since_str = tool_input.get("since_timestamp")
        since = datetime.fromisoformat(since_str) if since_str else None
        return {"comms": fetch_comms(conn, ctx.project_id, since)}
    if tool_name == "get_known_risks":
        return {"known_risks": ctx.known_risks}
    if tool_name == "upsert_risk":
        key = tool_input["risk_key"]
        suggested_action = tool_input.get("suggested_action")
        if key in ctx.risk_candidates_by_key:
            upsert_risk_from_candidate(conn, ctx.project_id, key, ctx.risk_candidates_by_key[key], suggested_action)
        elif key in ctx.issue_candidates_by_key:
            upsert_issue_from_candidate(conn, ctx.project_id, key, ctx.issue_candidates_by_key[key], suggested_action)
        else:
            return {"error": "unknown risk_key"}
        ctx.written_keys.add(key)
        return {"upserted": True, "risk_key": key}
    if tool_name == "flag_for_orchestrator":
        log_orchestrator_escalation(conn, ctx.org_id, ctx.project_id, tool_input["reason"], auto=False)
        return {"flagged": True}
    raise ValueError(f"unknown tool: {tool_name}")
