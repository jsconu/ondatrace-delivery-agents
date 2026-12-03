"""Claude tool-use definitions and dispatch for the Task Update Agent's one tool, plus the fetch/
apply/reject functions the webapp review queue uses directly (never through the LLM tool loop).

`suggest_task_update`'s input schema only accepts `{task_id, field, new_value, rationale}` -- the
model references an already-shown native task by id and proposes one field's new value; whether
that write applies immediately or queues for human approval is decided by the central deterministic
action policy (operating mode plus consequence guardrails), never by the model.
"""

from __future__ import annotations

from datetime import date

from pmo_agents.action_policy import ActionKind, decide_action
from pmo_agents.risk_agent.tools import fetch_dependencies
from pmo_agents.schedule.milestone_impact import compute_upstream_milestones
from pmo_agents.schedule.source_refresh import approved_task_fields, lock_source_refresh

_VALID_FIELDS = ("status", "owner", "due_date", "planned_start_date")
_DATE_FIELDS = ("due_date", "planned_start_date")
# Matches status_agent.rubric.DEFAULT_THRESHOLDS's own not_started/blocked/done-status vocabulary
# (plus "in_progress", the implicit fallback bucket everywhere else) -- a code-level guard, not
# just prompt guidance, since the model drifting to a synonym like "completed" would silently break
# every other agent's exact-string status matching (task_done_statuses, etc.).
_VALID_STATUS_VALUES = ("not_started", "in_progress", "blocked", "done", "cancelled")

TOOL_DEFINITIONS = [
    {
        "name": "suggest_task_update",
        "description": (
            "Propose that one field on an already-shown native task should change, grounded in "
            "its recent update history or comms mentions. Whether this applies immediately or "
            "queues for human approval depends on the project's own operating mode -- not "
            "something you choose."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "field": {"type": "string", "enum": list(_VALID_FIELDS)},
                "new_value": {"type": "string"},
                "rationale": {"type": "string"},
            },
            "required": ["task_id", "field", "new_value", "rationale"],
        },
    },
]


def fetch_native_tasks(conn, project_id: str) -> list[dict]:
    """Only tasks with no external_id -- this agent never targets a connector-synced task
    (deliberately, per Phase 30's Context: real conflict detection between this agent and a PPM
    resync is out of scope, not made worse by adding a second unaware writer)."""
    rows = conn.execute(
        "SELECT t.id, t.title, t.owner, t.status, t.due_date, t.planned_start_date, "
        "COALESCE(bi.customer_facing, false) AS customer_facing "
        "FROM tasks t LEFT JOIN backlog_items bi ON bi.id = t.backlog_item_id "
        "WHERE t.project_id = %s AND t.external_id IS NULL",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_pending_task_updates(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT tul.*, t.title AS task_title FROM task_update_log tul "
        "JOIN tasks t ON t.id = tul.task_id "
        "WHERE tul.project_id = %s AND tul.status = 'pending' ORDER BY tul.created_at DESC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_tasks_with_milestone_links(conn, project_id: str) -> list[dict]:
    """Every task in the project with whichever milestone its backlog item links to, if any --
    LEFT JOINs all the way through (a task with no backlog_item_id, or a backlog item with no
    linked_milestone_id, correctly comes back with both fields NULL, not excluded). The shape
    schedule.milestone_impact.compute_upstream_milestones expects."""
    rows = conn.execute(
        "SELECT t.id, bi.linked_milestone_id, pm.name AS linked_milestone_name "
        "FROM tasks t "
        "LEFT JOIN backlog_items bi ON bi.id = t.backlog_item_id "
        "LEFT JOIN project_milestones pm ON pm.id = bi.linked_milestone_id "
        "WHERE t.project_id = %s",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_pending_task_updates_with_milestone_impact(conn, project_id: str) -> list[dict]:
    """fetch_pending_task_updates, each row additionally carrying `upstream_milestones` -- the
    review-queue's "takeaway" about what this change could affect downstream (BACKLOG.md item 7).
    Computed fresh here rather than stored on task_update_log at suggestion time, so it can never
    go stale relative to a dependency added or removed since the suggestion was created."""
    pending = fetch_pending_task_updates(conn, project_id)
    if not pending:
        return pending
    tasks = fetch_tasks_with_milestone_links(conn, project_id)
    dependencies = fetch_dependencies(conn, project_id)
    for row in pending:
        row["upstream_milestones"] = compute_upstream_milestones(str(row["task_id"]), tasks, dependencies)
    return pending


def fetch_task_update_history(conn, project_id: str, limit: int = 50) -> list[dict]:
    """Every status, most recent first -- the human-readable "summary of changes" this whole
    initiative was asked for. Digest/report GENERATION (daily/weekly/monthly) stays a separate,
    later phase, but this is already the queryable source for it."""
    rows = conn.execute(
        "SELECT tul.*, t.title AS task_title FROM task_update_log tul "
        "JOIN tasks t ON t.id = tul.task_id "
        "WHERE tul.project_id = %s ORDER BY tul.created_at DESC LIMIT %s",
        (project_id, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_task_update_history_batch(conn, project_ids: list[str], since) -> dict:
    """Mirrors portfolio_agent.tools.fetch_tasks_batch's exact shape -- the Digest Agent's (Phase
    31) batched sibling of fetch_task_update_history, filtered to changes that actually took effect
    (auto_applied or approved -- never a still-pending or rejected suggestion) since `since`."""
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT tul.*, t.title AS task_title FROM task_update_log tul "
        "JOIN tasks t ON t.id = tul.task_id "
        "WHERE tul.project_id = ANY(%s) AND tul.created_at >= %s "
        "AND tul.status IN ('auto_applied', 'approved') ORDER BY tul.created_at DESC",
        (project_ids, since),
    ).fetchall()
    batch: dict = {pid: [] for pid in project_ids}
    for row in rows:
        batch.setdefault(str(row["project_id"]), []).append(dict(row))
    return batch


def _serialize_value(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _parse_value_for_column(field: str, value: str | None):
    if value is None:
        return None
    if field in _DATE_FIELDS:
        return date.fromisoformat(value)
    return value


def suggest_task_update(conn, ctx, task_id: str, field: str, new_value: str, rationale: str) -> dict:
    if field not in _VALID_FIELDS:
        return {"error": f"unknown field: {field!r}, must be one of {_VALID_FIELDS}"}
    if field == "status" and new_value not in _VALID_STATUS_VALUES:
        return {"error": f"invalid status value: {new_value!r}, must be one of {_VALID_STATUS_VALUES}"}
    task = ctx.native_tasks_by_id.get(str(task_id))
    if task is None:
        return {"error": "unknown task_id (not a native task shown this run)"}
    with conn.transaction():
        current = conn.execute('SELECT t.*, p.org_id FROM tasks t JOIN projects p ON p.id = t.project_id '
                               'WHERE t.id = %s AND t.project_id = %s AND t.external_id IS NULL FOR UPDATE OF t',
                               (task_id, ctx.project_id)).fetchone()
        if current is None:
            return {'error': 'the task is no longer a native task in this project'}
        if _serialize_value(current[field]) != _serialize_value(task.get(field)):
            return {'error': 'the task changed since it was shown; read its current state again'}
        protected = field in approved_task_fields(conn, str(current['org_id']), ctx.project_id, str(task_id))
        return _suggest_current_task_update(conn, ctx, task_id, field, new_value, rationale, task, protected)


def _suggest_current_task_update(conn, ctx, task_id, field, new_value, rationale, task, protected):

    existing_pending = conn.execute(
        "SELECT id FROM task_update_log WHERE task_id = %s AND field = %s AND status = 'pending'",
        (task_id, field),
    ).fetchone()
    if existing_pending:
        return {"skipped": True, "reason": "a pending suggestion for this task/field already exists"}

    previous_value = _serialize_value(task.get(field))
    parsed_new_value = _parse_value_for_column(field, new_value)
    serialized_new_value = _serialize_value(parsed_new_value)

    policy = decide_action(
        ActionKind.TASK_UPDATE,
        operating_mode=ctx.operating_mode,
        customer_facing=bool(task.get("customer_facing")),
    )

    if policy.may_execute and not protected:
        # `field` is validated against _VALID_FIELDS above, a fixed whitelist -- never an untrusted
        # string -- so interpolating it as a column name here carries no injection risk.
        conn.execute(f"UPDATE tasks SET {field} = %s WHERE id = %s", (parsed_new_value, task_id))
        row = conn.execute(
            "INSERT INTO task_update_log (project_id, task_id, field, previous_value, new_value, "
            "rationale, status) VALUES (%s, %s, %s, %s, %s, %s, 'auto_applied') RETURNING id",
            (ctx.project_id, task_id, field, previous_value, serialized_new_value, rationale),
        ).fetchone()
        ctx.applied_count += 1
        task[field] = parsed_new_value
        return {"applied": True, "log_id": str(row["id"]), "policy_reason": policy.reason}

    row = conn.execute(
        "INSERT INTO task_update_log (project_id, task_id, field, previous_value, new_value, "
        "rationale, status) VALUES (%s, %s, %s, %s, %s, %s, 'pending') RETURNING id",
        (ctx.project_id, task_id, field, previous_value, serialized_new_value, rationale),
    ).fetchone()
    ctx.suggested_count += 1
    reason = 'An active approved decision for this field requires human review before replacement.' if protected else policy.reason
    return {"suggested": True, "log_id": str(row["id"]), "policy_reason": reason}


def dispatch_tool_call(conn, ctx, tool_name: str, tool_input: dict) -> dict:
    if tool_name == "suggest_task_update":
        return suggest_task_update(
            conn, ctx, tool_input["task_id"], tool_input["field"],
            tool_input["new_value"], tool_input["rationale"],
        )
    raise ValueError(f"unknown tool: {tool_name}")


def apply_pending_task_update(conn, project_id: str, log_id: str, reviewed_by: str) -> dict:
    """Human approval action (webapp only, never the LLM tool loop). Re-checks the task's CURRENT
    value for that field still matches the row's stored previous_value before applying -- fails
    closed if it's drifted since the suggestion was created (e.g. a later auto-applied change to
    the same task), returning a clear error rather than silently overwriting with stale context."""
    with conn.transaction():
        org_id = lock_source_refresh(conn, project_id)
        row = conn.execute(
            "SELECT * FROM task_update_log WHERE id = %s AND project_id = %s AND status = 'pending' FOR UPDATE",
            (log_id, project_id),
        ).fetchone()
        if row is None:
            return {"applied": False, "error": "no pending suggestion found for this project"}
        field = row['field']
        if field not in _VALID_FIELDS or (field == 'status' and row['new_value'] not in _VALID_STATUS_VALUES):
            return {'applied': False, 'error': 'the suggested task field or value is unsupported'}
        current = conn.execute(f'SELECT {field} FROM tasks WHERE id = %s AND project_id = %s FOR UPDATE',
                               (row['task_id'], project_id)).fetchone()
        if current is None:
            return {"applied": False, "error": "the underlying task no longer exists"}
        if _serialize_value(current[field]) != row['previous_value']:
            return {'applied': False, 'error': "the task's current value has changed since this suggestion was created"}
        parsed_new_value = _parse_value_for_column(field, row['new_value'])
        conn.execute(f'UPDATE tasks SET {field} = %s WHERE id = %s', (parsed_new_value, row['task_id']))
        conn.execute("UPDATE task_update_log SET status = 'approved', reviewed_by = %s, reviewed_at = now() WHERE id = %s",
                     (reviewed_by, log_id))
        from pmo_agents.portfolio_intelligence.decision_diffusion import record_approved_task_update, refresh_decision_impacts
        record_approved_task_update(conn, org_id, row, reviewed_by)
        refresh_decision_impacts(conn, org_id)
        return {'applied': True}


def reject_pending_task_update(conn, project_id: str, log_id: str, reviewed_by: str) -> dict:
    result = conn.execute(
        "UPDATE task_update_log SET status = 'rejected', reviewed_by = %s, reviewed_at = now() "
        "WHERE id = %s AND project_id = %s AND status = 'pending'",
        (reviewed_by, log_id, project_id),
    )
    return {"rejected": result.rowcount > 0}
