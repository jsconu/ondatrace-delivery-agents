"""Claude tool-use definitions and dispatch for Backlog/BA Agent's tools.

Unlike Intake, there's no per-conversation session object — context (org_id, project_id) is
threaded through dispatch explicitly by the caller (agent.py), since this agent has no
human-resumable conversation, just a single triggered run.

`score_priority` is deliberately NOT exposed as an LLM tool (see scoring.py) — per doc 07's "must
be explainable, not vibes-based" requirement, prioritization arithmetic stays deterministic code
the model never touches. Resequencing runs once at the end of every entry point via
`_resequence_and_persist`, not per tool call, since rank is relative to the whole backlog.
"""

from __future__ import annotations

from psycopg.types.json import Jsonb

from pmo_agents import agent_config
from pmo_agents.backlog_ba import change_control
from pmo_agents.backlog_ba.resequencing import resequence
from pmo_agents.similarity import find_candidates
from pmo_agents.status_agent.tools import fetch_milestones

TOOL_DEFINITIONS = [
    {
        "name": "get_charter",
        "description": "Read the project's finalized charter — objectives, scope_in/scope_out, success criteria, milestones.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_backlog",
        "description": "Read the full current backlog state for this project.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "find_similar_items",
        "description": (
            "Look up existing backlog items similar to a piece of request text, BEFORE creating "
            "a new item — surfaces candidates with similarity scores; you decide whether any is "
            "really the same request."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"request_text": {"type": "string"}},
            "required": ["request_text"],
        },
    },
    {
        "name": "create_or_update_item",
        "description": (
            "Create a new backlog item, or update an existing one by passing its "
            "backlog_item_id. For a NEW item classified scope_fit='out_of_scope', this does NOT "
            "add it to the backlog — it only logs a scope decision explaining the rejection."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "backlog_item_id": {"type": ["string", "null"], "description": "Set to update an existing item; omit/null to create a new one."},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
                "type": {"type": "string", "enum": ["epic", "story", "task"]},
                "parent_epic_id": {"type": ["string", "null"]},
                "scope_fit": {"type": "string", "enum": ["confirmed_in_scope", "needs_stakeholder_decision", "out_of_scope"]},
                "scope_fit_reasoning": {"type": "string"},
                "effort_estimate": {"type": "string", "enum": ["XS", "S", "M", "L", "XL", "unestimated"]},
                "linked_milestone_id": {"type": ["string", "null"]},
                "customer_facing": {
                    "type": "boolean",
                    "description": (
                        "True if a real customer/end-user -- not just the internal team -- would "
                        "actually notice or feel a defect/delay in this item, based on the "
                        "charter's stated users/scope. Defaults to false when unsure or the item "
                        "is purely internal/technical work."
                    ),
                },
                "value_score": {"type": ["integer", "null"], "description": "Your estimate, 1-5, of business value."},
                "dependency_urgency": {"type": ["integer", "null"], "description": "Your estimate, 1-5, of how urgently other work depends on this."},
                "time_criticality": {"type": ["integer", "null"], "description": "Your estimate, 1-5, of time criticality (WSJF only)."},
                "risk_reduction_opportunity_enablement": {"type": ["integer", "null"], "description": "Your estimate, 1-5 (WSJF only)."},
            },
            "required": ["title", "description", "type", "scope_fit", "scope_fit_reasoning"],
        },
    },
    {
        "name": "flag_scope_decision",
        "description": "Flag an already-existing backlog item for human scope-fit review, with reasoning.",
        "input_schema": {
            "type": "object",
            "properties": {
                "backlog_item_id": {"type": "string"},
                "reasoning": {"type": "string"},
            },
            "required": ["backlog_item_id", "reasoning"],
        },
    },
    {
        "name": "get_task_sync_state",
        "description": "Check whether task-execution state (from Status Agent) is available for this project.",
        "input_schema": {"type": "object", "properties": {}},
    },
]

_RAW_INPUT_FIELDS = (
    "value_score",
    "dependency_urgency",
    "time_criticality",
    "risk_reduction_opportunity_enablement",
)


def _get_charter(conn, project_id: str) -> dict:
    row = conn.execute(
        "SELECT id, org_id, project_name, problem_statement, objectives, success_criteria, "
        "scope_in, scope_out, status FROM projects WHERE id = %s",
        (project_id,),
    ).fetchone()
    charter = dict(row) if row else {}
    # get_charter's own tool description has always promised "milestones" -- this was the only
    # place that promise went unfulfilled (found while wiring up milestone-impact change control,
    # Phase 33: without seeing real milestone ids/names, the model has no way to ever populate
    # linked_milestone_id on create_or_update_item meaningfully). Reuses status_agent.tools's
    # existing read directly rather than duplicating the query.
    if charter:
        charter["milestones"] = fetch_milestones(conn, project_id)
    return charter


def _get_backlog(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, parent_epic_id, title, description, acceptance_criteria, type, scope_fit, "
        "scope_fit_reasoning, effort_estimate, priority_score, priority_rank, "
        "linked_milestone_id, status, pinned_override, customer_facing, accepted_at, accepted_by "
        "FROM backlog_items WHERE project_id = %s ORDER BY priority_rank ASC NULLS LAST",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_backlog_items(conn, project_id: str) -> list[dict]:
    """Public wrapper around _get_backlog so other modules (webapp) can reuse the same query
    without importing a dispatch-internal, underscore-prefixed function."""
    return _get_backlog(conn, project_id)


def create_backlog_item_manual(
    conn, project_id: str, title: str, item_type: str, scope_fit: str,
    effort_estimate: str = "unestimated", description: str | None = None,
    customer_facing: bool = False, linked_milestone_id: str | None = None,
) -> str:
    """Direct human creation via the webapp, deterministic CRUD with no LLM involved at all --
    the same shape as schedule.tools.create_task/create_milestone, not a variant of
    create_or_update_item. Deliberately bypasses Phase 33's milestone-change-control gate: that
    gate exists so a human reviews and approves a change the AGENT is proposing on its own
    initiative; a human directly filling out this form and clicking submit already IS that
    approval, the same reasoning that leaves Schedule's own creation forms ungated. priority_score/
    priority_rank are left null (matching a freshly-synced, not-yet-groomed item) until a real
    grooming pass scores it -- the backlog page's own rendering already treats a null score/rank
    as "—", so this needs no special-casing there.
    """
    row = conn.execute(
        "INSERT INTO backlog_items (project_id, title, description, type, scope_fit, "
        "effort_estimate, linked_milestone_id, status, customer_facing) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, 'backlog', %s) RETURNING id",
        (
            project_id, title, description, item_type, scope_fit, effort_estimate,
            linked_milestone_id, customer_facing,
        ),
    ).fetchone()
    return str(row["id"])


def _find_similar_items(conn, project_id: str, request_text: str) -> dict:
    config = agent_config.get_config(conn, "backlog_ba", "duplicate_detection", None) or {}
    threshold = config.get("threshold", 0.35)
    limit = config.get("limit", 5)
    existing = _get_backlog(conn, project_id)
    candidates = find_candidates(request_text, existing, threshold=threshold, limit=limit)
    return {"candidates": candidates}


def _fetch_item_for_gate(conn, backlog_item_id: str) -> dict | None:
    row = conn.execute(
        "SELECT id, linked_milestone_id, scope_fit FROM backlog_items WHERE id = %s",
        (backlog_item_id,),
    ).fetchone()
    return dict(row) if row else None


def _create_or_update_item(conn, project_id: str, tool_input: dict, bypass_gate: bool = False) -> dict:
    backlog_item_id = tool_input.get("backlog_item_id")
    scope_fit = tool_input["scope_fit"]
    raw_inputs = {k: tool_input.get(k) for k in _RAW_INPUT_FIELDS}

    if not bypass_gate:
        existing_item = _fetch_item_for_gate(conn, backlog_item_id) if backlog_item_id is not None else None
        impact = change_control.determine_milestone_impact(conn, project_id, existing_item, tool_input)
        if impact is not None:
            return change_control.queue_milestone_change(conn, project_id, tool_input, impact)

    if backlog_item_id is None and scope_fit == "out_of_scope":
        # New request flagged out of scope — flag rather than add to the backlog.
        conn.execute(
            "INSERT INTO scope_decisions_queue (project_id, backlog_item_id, reasoning, status) "
            "VALUES (%s, NULL, %s, 'open')",
            (project_id, f"[out_of_scope] {tool_input['scope_fit_reasoning']} — rejected: "
                          f"{tool_input['title']}: {tool_input['description']}"),
        )
        return {"created": False, "scope_decision_logged": True}

    item_type = tool_input["type"]
    acceptance_criteria = tool_input.get("acceptance_criteria") or []
    if item_type == "story" and not acceptance_criteria:
        # Reject rather than silently persist with an empty list -- the input_schema's "required"
        # list can't force a non-empty array, and doc 07's own acceptance criterion is that every
        # story has concrete, testable acceptance criteria, not just an epic-level summary. Mirrors
        # Comms Agent's/Risk Agent's "reject with an error, never silently accept" pattern; the
        # model sees this as a normal tool_result error and can retry within the same run.
        return {"error": "story items must include at least one acceptance_criteria entry describing a concrete, testable condition"}

    if backlog_item_id is None:
        row = conn.execute(
            "INSERT INTO backlog_items (project_id, title, description, acceptance_criteria, "
            "type, parent_epic_id, scope_fit, scope_fit_reasoning, effort_estimate, "
            "linked_milestone_id, status, priority_inputs, customer_facing) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'backlog', %s, %s) RETURNING id",
            (
                project_id,
                tool_input["title"],
                tool_input["description"],
                Jsonb(acceptance_criteria),
                item_type,
                tool_input.get("parent_epic_id"),
                scope_fit,
                tool_input["scope_fit_reasoning"],
                tool_input.get("effort_estimate", "unestimated"),
                tool_input.get("linked_milestone_id"),
                Jsonb(raw_inputs),
                tool_input.get("customer_facing", False),
            ),
        ).fetchone()
        backlog_item_id = str(row["id"])
        action = "created"
    else:
        # customer_facing uses COALESCE(%s, customer_facing) rather than a plain overwrite: an
        # update call that doesn't mention customer_facing at all (e.g. a grooming pass only
        # tweaking title/description) must not silently reset a previously-set true value back to
        # false -- only an EXPLICIT true/false in this call should change it.
        conn.execute(
            "UPDATE backlog_items SET title=%s, description=%s, acceptance_criteria=%s, type=%s, "
            "parent_epic_id=%s, scope_fit=%s, scope_fit_reasoning=%s, effort_estimate=%s, "
            "linked_milestone_id=%s, stale_cycle_count=0, "
            "customer_facing=COALESCE(%s, customer_facing) WHERE id=%s",
            (
                tool_input["title"],
                tool_input["description"],
                Jsonb(acceptance_criteria),
                item_type,
                tool_input.get("parent_epic_id"),
                scope_fit,
                tool_input["scope_fit_reasoning"],
                tool_input.get("effort_estimate", "unestimated"),
                tool_input.get("linked_milestone_id"),
                tool_input.get("customer_facing"),
                backlog_item_id,
            ),
        )
        action = "updated"

    if scope_fit in ("needs_stakeholder_decision", "out_of_scope"):
        conn.execute(
            "INSERT INTO scope_decisions_queue (project_id, backlog_item_id, reasoning, status) "
            "VALUES (%s, %s, %s, 'open')",
            (project_id, backlog_item_id, tool_input["scope_fit_reasoning"]),
        )

    return {"backlog_item_id": backlog_item_id, "action": action}


def _flag_scope_decision(conn, project_id: str, tool_input: dict) -> dict:
    conn.execute(
        "INSERT INTO scope_decisions_queue (project_id, backlog_item_id, reasoning, status) "
        "VALUES (%s, %s, %s, 'open')",
        (project_id, tool_input["backlog_item_id"], tool_input["reasoning"]),
    )
    return {"logged": True}


def _get_task_sync_state(conn, project_id: str) -> dict:
    # Status Agent doesn't exist yet. Risk Agent (also not yet built) will own scope-creep
    # detection in already-active tasks; this agent only screens scope-fit BEFORE something
    # becomes a task, so there's no overlap to resolve here — a future Risk Agent implementer
    # should not duplicate this agent's pre-backlog scope-fit check.
    return {"available": False, "note": "Status Agent not implemented yet; task sync state not available."}


def load_prioritization_config(conn, org_id: str) -> dict:
    method_cfg = agent_config.get_config(conn, "backlog_ba", "prioritization_method", org_id) or {}
    weights_cfg = agent_config.get_config(conn, "backlog_ba", "prioritization_weights", org_id) or {}
    return {"method": method_cfg.get("method", "value_effort"), **weights_cfg}


def resequence_and_persist(conn, project_id: str, org_id: str) -> list[dict]:
    config = load_prioritization_config(conn, org_id)
    rows = conn.execute(
        "SELECT id, priority_inputs, pinned_override, priority_rank, stale_cycle_count, "
        "created_at, customer_facing FROM backlog_items WHERE project_id = %s AND status != 'done'",
        (project_id,),
    ).fetchall()
    items = [dict(row) for row in rows]
    result = resequence(items, config)
    for item in result:
        conn.execute(
            "UPDATE backlog_items SET priority_score=%s, priority_inputs=%s, priority_rank=%s, "
            "priority_rank_previous=%s, stale_cycle_count=%s WHERE id=%s",
            (
                item["priority_score"],
                Jsonb(item["priority_inputs"]),
                item["priority_rank"],
                item["priority_rank_previous"],
                item["stale_cycle_count"],
                item["id"],
            ),
        )
    return result


def fetch_unaccepted_epics(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, title, accepted_at, accepted_by FROM backlog_items "
        "WHERE project_id = %s AND type = 'epic' AND accepted_at IS NULL",
        (project_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def accept_deliverable(conn, project_id: str, backlog_item_id: str, accepted_by: str) -> dict:
    """Formal acceptance of one epic-level deliverable by a stakeholder -- the gate close_project
    checks before letting projects.status become 'closed'. Restricted to type='epic' rows: only
    epics represent "deliverables" in this product's model; stories/tasks are operational detail
    that doesn't need its own formal client sign-off."""
    row = conn.execute(
        "UPDATE backlog_items SET accepted_at = now(), accepted_by = %s "
        "WHERE id = %s AND project_id = %s AND type = 'epic' RETURNING id",
        (accepted_by, backlog_item_id, project_id),
    ).fetchone()
    return {"accepted": row is not None}


def close_project(conn, org_id: str, project_id: str) -> dict:
    """Project closure is a clean, binary event gated on every deliverable (epic-type backlog item)
    being formally accepted -- a PM-interview-calibrated finding. Idempotent (re-closing an already
    -closed project is a no-op success, mirrors mark_draft_approved's idempotency), and only allowed
    from 'finalized' (never from a project that hasn't even been finalized yet).

    Documented limitation, not solved here: a project with zero epic-type backlog items has nothing
    to gate on and would trivially pass -- an unusual case in practice (Backlog/BA's own
    decomposition always creates epics for a charter with real objectives), not engineered around."""
    project = conn.execute(
        "SELECT status FROM projects WHERE id = %s AND org_id = %s", (project_id, org_id)
    ).fetchone()
    if project is None:
        return {"closed": False, "error": "project not found"}
    if project["status"] == "closed":
        return {"closed": True, "already_closed": True}
    if project["status"] != "finalized":
        return {
            "closed": False,
            "error": f"project must be finalized before it can be closed (current status: {project['status']})",
        }

    unaccepted = fetch_unaccepted_epics(conn, project_id)
    if unaccepted:
        return {"closed": False, "unaccepted_epics": unaccepted}

    row = conn.execute(
        "UPDATE projects SET status = 'closed', closed_at = now() WHERE id = %s AND org_id = %s RETURNING id",
        (project_id, org_id),
    ).fetchone()
    return {"closed": row is not None}


def compute_health_summary(conn, project_id: str, stale_threshold: int = 3) -> dict:
    rows = conn.execute(
        "SELECT id, title, stale_cycle_count, linked_milestone_id, effort_estimate FROM "
        "backlog_items WHERE project_id = %s AND status != 'done'",
        (project_id,),
    ).fetchall()
    stale_items = [dict(r) for r in rows if r["stale_cycle_count"] >= stale_threshold]
    orphaned_items = [dict(r) for r in rows if r["linked_milestone_id"] is None]
    unestimated_count = sum(1 for r in rows if r["effort_estimate"] in (None, "unestimated"))
    return {
        "stale_items": stale_items,
        "orphaned_items": orphaned_items,
        "unestimated_count": unestimated_count,
    }


def dispatch_tool_call(conn, org_id: str, project_id: str, tool_name: str, tool_input: dict) -> dict:
    if tool_name == "get_charter":
        return _get_charter(conn, project_id)
    if tool_name == "get_backlog":
        return {"items": _get_backlog(conn, project_id)}
    if tool_name == "find_similar_items":
        return _find_similar_items(conn, project_id, tool_input["request_text"])
    if tool_name == "create_or_update_item":
        return _create_or_update_item(conn, project_id, tool_input)
    if tool_name == "flag_scope_decision":
        return _flag_scope_decision(conn, project_id, tool_input)
    if tool_name == "get_task_sync_state":
        return _get_task_sync_state(conn, project_id)
    raise ValueError(f"unknown tool: {tool_name}")
