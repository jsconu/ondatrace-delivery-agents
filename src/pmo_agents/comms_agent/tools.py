"""Claude tool-use definitions and dispatch for Comms Agent's tools.

Tool schema is built PER RUN (`build_tool_definitions(ctx)`), since whether
`acknowledged_findings`/`explicit_ask` are required depends on data known before the loop starts --
an extension of Status/Risk's "narrow the input schema" trick to a schema that varies by run.
`approval_status` is a hardcoded literal `'draft'` in every INSERT -- not even present in any
tool's input schema, since doc 05 says this must never vary in v1.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from psycopg.types.json import Jsonb

from pmo_agents import agent_config
from pmo_agents.comms_agent.guardrails import validate_acknowledgment


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    return str(o)


def _jsonb(value) -> Jsonb:
    return Jsonb(value, dumps=lambda v: json.dumps(v, default=_json_default))


def fetch_source_records(conn, source_refs: list[dict]) -> list[dict]:
    """Resolves each {source_type, source_id} ref against its table, tagging the row with
    source_type/source_id. Refs that don't resolve (bogus/deleted id) are silently omitted --
    callers check for partial vs. total resolution against len(source_refs)."""
    records = []
    for ref in source_refs:
        source_type = ref.get("source_type")
        source_id = ref.get("source_id")
        if source_type == "status":
            row = conn.execute("SELECT * FROM status_reports WHERE id = %s", (source_id,)).fetchone()
        elif source_type == "risk":
            row = conn.execute("SELECT * FROM risk_register WHERE id = %s", (source_id,)).fetchone()
        elif source_type == "issue":
            row = conn.execute("SELECT * FROM issue_log WHERE id = %s", (source_id,)).fetchone()
        elif source_type == "portfolio":
            row = conn.execute("SELECT * FROM portfolio_reports WHERE id = %s", (source_id,)).fetchone()
        else:
            row = None
        if row is not None:
            record = dict(row)
            record["source_type"] = source_type
            record["source_id"] = source_id
            records.append(record)
    return records


def fetch_style_config(conn, org_id: str) -> dict:
    return agent_config.get_config(conn, "comms", "comms_style", org_id) or {}


def fetch_customer_contacts(conn, project_id: str | None) -> list[dict]:
    """First-ever read of project_stakeholders anywhere in this codebase -- every other touchpoint
    is write-only (Intake's own DELETE+INSERT). Returns only stakeholders flagged as owning the
    primary customer relationship; [] for an org-level draft with no single resolved project, or a
    project with none flagged -- either way, "nothing to report," never an error."""
    if not project_id:
        return []
    rows = conn.execute(
        "SELECT name, role, org, contact_info FROM project_stakeholders "
        "WHERE project_id = %s AND is_customer_contact = true",
        (project_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_stakeholder_influence(conn, project_id: str | None) -> list[dict]:
    """Comms Agent's second-ever read of project_stakeholders (PM-interview-calibrated,
    2026-09-01: "communication depth should be driven by influence, not role"). Only returns
    stakeholders whose influence has actually been assessed -- [] for an org-level draft, or a
    project with none assessed, same "nothing to report" shape as fetch_customer_contacts."""
    if not project_id:
        return []
    rows = conn.execute(
        "SELECT name, role, influence_level FROM project_stakeholders "
        "WHERE project_id = %s AND influence_level IS NOT NULL "
        "ORDER BY CASE influence_level WHEN 'high' THEN 0 WHEN 'medium' THEN 1 ELSE 2 END",
        (project_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_comms_draft_history(conn, project_id: str) -> list[dict]:
    """Every comms_drafts row for this project, any audience/approval_status, oldest first -- for
    the closing retrospective (Phase 34), which needs the full history of what was communicated,
    not just a single draft lookup."""
    rows = conn.execute(
        "SELECT * FROM comms_drafts WHERE project_id = %s ORDER BY created_at ASC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_highest_project_influence_level(conn, project_id: str) -> str | None:
    """Reuses fetch_stakeholder_influence's own high-first ordering directly -- the single
    highest-influence assessed stakeholder for this project, or None if none have been assessed
    (PM-interview-calibrated cadence, 2026-09-02: no assessed influence means no real signal to
    drive send frequency off of, so cadence is skipped entirely rather than guessed)."""
    stakeholders = fetch_stakeholder_influence(conn, project_id)
    return stakeholders[0]["influence_level"] if stakeholders else None


def build_tool_definitions(ctx) -> list[dict]:
    save_draft_props = {"draft_text": {"type": "string"}}
    save_draft_required = ["draft_text"]

    if ctx.requires_ack.required:
        save_draft_props["acknowledged_findings"] = {
            "type": "array",
            "description": "One entry per required finding, restating its exact classification.",
            "items": {
                "type": "object",
                "properties": {
                    "source_type": {"type": "string"},
                    "source_id": {"type": "string"},
                    "classification": {"type": "string"},
                },
                "required": ["source_type", "source_id", "classification"],
            },
        }
        save_draft_required.append("acknowledged_findings")

    if ctx.audience == "escalation":
        save_draft_props["explicit_ask"] = {
            "type": "string",
            "description": "The specific decision/action needed from the recipient.",
        }
        save_draft_required.append("explicit_ask")

    return [
        {
            "name": "get_source_data",
            "description": "Read one of this run's authorized source records in full, by source_id.",
            "input_schema": {
                "type": "object",
                "properties": {"source_id": {"type": "string"}},
                "required": ["source_id"],
            },
        },
        {
            "name": "get_comms_style_config",
            "description": "Read the org's full comms style preferences.",
            "input_schema": {"type": "object", "properties": {}},
        },
        {
            "name": "save_draft",
            "description": (
                "Save this run's communication draft. If required findings exist, "
                "acknowledged_findings must restate each one's exact classification or this call "
                "is rejected."
            ),
            "input_schema": {
                "type": "object",
                "properties": save_draft_props,
                "required": save_draft_required,
            },
        },
        {
            "name": "flag_missing_data",
            "description": "Flag that the available source data is insufficient to draft a meaningful communication.",
            "input_schema": {
                "type": "object",
                "properties": {"reason": {"type": "string"}},
                "required": ["reason"],
            },
        },
    ]


def _insert_draft(conn, ctx, draft_text: str) -> dict:
    row = conn.execute(
        "INSERT INTO comms_drafts (project_id, org_id, audience, draft_text, source_refs, approval_status) "
        "VALUES (%s, %s, %s, %s, %s, 'draft') RETURNING id",
        (ctx.project_id, ctx.org_id, ctx.audience, draft_text, _jsonb(ctx.source_refs)),
    ).fetchone()
    ctx.saved = True
    ctx.draft_id = str(row["id"])
    return {"saved": True, "draft_id": ctx.draft_id}


def update_draft_text(conn, draft_id: str, draft_text: str) -> dict:
    """Guarded UPDATE for the review UI -- only succeeds while approval_status == 'draft'. Returns
    {"updated": bool} rather than raising: a draft that got approved/rejected out from under an
    open edit (no locking in a no-auth review UI) is a normal race to handle gracefully, not a
    caller-error condition. No version history -- v1 minimal, straight UPDATE."""
    row = conn.execute(
        "UPDATE comms_drafts SET draft_text = %s WHERE id = %s AND approval_status = 'draft' "
        "RETURNING id",
        (draft_text, draft_id),
    ).fetchone()
    return {"updated": row is not None}


def save_draft(conn, ctx, tool_input: dict) -> dict:
    if ctx.saved:
        return {"error": "draft already saved this run"}

    ok, error = validate_acknowledgment(ctx.requires_ack, tool_input.get("acknowledged_findings"))
    if not ok:
        return {"error": error}

    if ctx.audience == "escalation":
        explicit_ask = (tool_input.get("explicit_ask") or "").strip()
        if not explicit_ask:
            return {"error": "explicit_ask is required and must be non-blank for escalation audience"}

    return _insert_draft(conn, ctx, tool_input["draft_text"])


def save_fallback_draft(conn, ctx) -> dict:
    """Deterministic-only save used when the loop ends without the model producing a compliant
    save_draft call -- built only from ctx.requires_ack, never from anything the model said, so a
    wrong self-report can never reach the DB regardless of what the model tried."""
    if ctx.saved:
        return {"error": "draft already saved this run"}

    lines = []
    if ctx.requires_ack.required:
        for f in ctx.requires_ack.findings:
            lines.append(f"- {f['source_type']} {f['source_id']}: {f['classification']}")
    else:
        lines.append("- No significant findings requiring acknowledgment this run.")

    if ctx.audience == "escalation":
        lines.insert(0, "ACTION NEEDED: review the findings below and decide next steps.")

    draft_text = "Draft synthesis unavailable this run. Key findings:\n" + "\n".join(lines)
    return _insert_draft(conn, ctx, draft_text)


def log_missing_data(conn, org_id: str, project_id: str | None, reason: str, auto: bool) -> None:
    conn.execute(
        "INSERT INTO orchestration_log (org_id, event_type, routing_decision) "
        "VALUES (%s, 'comms_missing_data', %s)",
        (org_id, _jsonb({"project_id": project_id, "reason": reason, "auto": auto})),
    )


def dispatch_tool_call(conn, ctx, tool_name: str, tool_input: dict) -> dict:
    if tool_name == "get_source_data":
        source_id = tool_input.get("source_id")
        match = next((r for r in ctx.source_records if r["source_id"] == source_id), None)
        if match is None:
            return {"error": "source_id not in this run's source_refs"}
        return match
    if tool_name == "get_comms_style_config":
        return ctx.style_config
    if tool_name == "save_draft":
        return save_draft(conn, ctx, tool_input)
    if tool_name == "flag_missing_data":
        log_missing_data(conn, ctx.org_id, ctx.project_id, tool_input["reason"], auto=False)
        ctx.flagged_missing_data = True
        return {"flagged": True}
    raise ValueError(f"unknown tool: {tool_name}")
