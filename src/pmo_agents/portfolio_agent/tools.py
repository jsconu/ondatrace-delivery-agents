"""Claude tool-use definitions and dispatch for Portfolio Agent's tools. `save_portfolio_report`'s
input schema only accepts optional theme/reason_summary text layered onto already-computed
structure -- portfolio_health/attention_needed ranking/top_risks membership/severity/trend/
budget_rollup are already computed and not settable here. Unlike Comms Agent's per-run schema,
this one is static (the same two optional batch fields every run), so TOOL_DEFINITIONS is a
plain module-level constant like Status/Risk Agent's.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from psycopg.types.json import Jsonb

TOOL_DEFINITIONS = [
    {
        "name": "get_portfolio_context",
        "description": "Read the full already-computed rollup for this run (health, attention_needed, top_risks, budget_rollup, trend).",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_project_detail",
        "description": "Read one project's latest status and open risks, for grounding theme/reason authorship.",
        "input_schema": {
            "type": "object",
            "properties": {"project_id": {"type": "string"}},
            "required": ["project_id"],
        },
    },
    {
        "name": "save_portfolio_report",
        "description": (
            "Save this run's portfolio rollup. All computed structure (health/ranking/risk "
            "membership/severity/trend/budget) is already decided and NOT settable here -- only "
            "optional theme/reason_summary text layered onto already-identified groups/projects."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "risk_group_themes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"group_key": {"type": "string"}, "theme": {"type": "string"}},
                        "required": ["group_key", "theme"],
                    },
                },
                "attention_reason_summaries": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"project_id": {"type": "string"}, "reason_summary": {"type": "string"}},
                        "required": ["project_id", "reason_summary"],
                    },
                },
            },
            "required": [],
        },
    },
    {
        "name": "flag_for_orchestrator",
        "description": "Flag this portfolio for orchestrator/human attention with a reason.",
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


def get_active_projects(conn, org_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT id, project_name FROM projects WHERE org_id = %s AND status = 'finalized'",
        (org_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_latest_status_batch(conn, project_ids: list[str]) -> dict:
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT DISTINCT ON (project_id) * FROM status_reports "
        "WHERE project_id = ANY(%s) ORDER BY project_id, created_at DESC",
        (project_ids,),
    ).fetchall()
    return {str(row["project_id"]): dict(row) for row in rows}


def fetch_open_risks_batch(conn, project_ids: list[str]) -> dict:
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT * FROM risk_register WHERE project_id = ANY(%s) AND still_open = true",
        (project_ids,),
    ).fetchall()
    batch: dict = {pid: [] for pid in project_ids}
    for row in rows:
        batch.setdefault(str(row["project_id"]), []).append(dict(row))
    return batch


def fetch_open_issues_batch(conn, project_ids: list[str]) -> dict:
    """Mirrors fetch_open_risks_batch exactly, against issue_log (PM-interview-calibrated split,
    2026-09-01) -- status='open' takes the place of still_open=true."""
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT * FROM issue_log WHERE project_id = ANY(%s) AND status = 'open'",
        (project_ids,),
    ).fetchall()
    batch: dict = {pid: [] for pid in project_ids}
    for row in rows:
        batch.setdefault(str(row["project_id"]), []).append(dict(row))
    return batch


def fetch_tasks_batch(conn, project_ids: list[str]) -> dict:
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT * FROM tasks WHERE project_id = ANY(%s)", (project_ids,)
    ).fetchall()
    batch: dict = {pid: [] for pid in project_ids}
    for row in rows:
        batch.setdefault(str(row["project_id"]), []).append(dict(row))
    return batch


def fetch_prior_portfolio_report(conn, org_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM portfolio_reports WHERE org_id = %s ORDER BY created_at DESC LIMIT 1",
        (org_id,),
    ).fetchone()
    return dict(row) if row else None


def _insert_report(conn, ctx) -> dict:
    row = conn.execute(
        "INSERT INTO portfolio_reports (org_id, portfolio_health, top_risks, budget_rollup, "
        "attention_needed, trend) VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (
            ctx.org_id, _jsonb(ctx.portfolio_health), _jsonb(ctx.risk_groups),
            _jsonb(ctx.budget_rollup), _jsonb(ctx.attention_needed), ctx.trend,
        ),
    ).fetchone()
    ctx.saved = True
    ctx.portfolio_report_id = str(row["id"])
    return {"saved": True, "portfolio_report_id": ctx.portfolio_report_id}


def save_portfolio_report(conn, ctx, tool_input: dict) -> dict:
    if ctx.saved:
        return {"error": "portfolio report already saved this run"}

    invalid_group_keys = []
    for entry in tool_input.get("risk_group_themes", []) or []:
        group = ctx.risk_groups_by_key.get(entry.get("group_key"))
        if group is None:
            invalid_group_keys.append(entry.get("group_key"))
            continue
        group["theme"] = entry["theme"]

    invalid_project_ids = []
    for entry in tool_input.get("attention_reason_summaries", []) or []:
        item = ctx.attention_by_project_id.get(entry.get("project_id"))
        if item is None:
            invalid_project_ids.append(entry.get("project_id"))
            continue
        item["reason_summary"] = entry["reason_summary"]

    result = _insert_report(conn, ctx)
    if invalid_group_keys:
        result["invalid_group_keys"] = invalid_group_keys
    if invalid_project_ids:
        result["invalid_project_ids"] = invalid_project_ids
    return result


def save_fallback_portfolio_report(conn, ctx) -> dict:
    """Deterministic-only save used when the loop ends without the model calling
    save_portfolio_report -- uses the already-computed default themes/reasons, never model prose."""
    if ctx.saved:
        return {"error": "portfolio report already saved this run"}
    return _insert_report(conn, ctx)


def dispatch_tool_call(conn, ctx, tool_name: str, tool_input: dict) -> dict:
    if tool_name == "get_portfolio_context":
        return {
            "portfolio_health": ctx.portfolio_health,
            "attention_needed": ctx.attention_needed,
            "top_risks": ctx.risk_groups,
            "budget_rollup": ctx.budget_rollup,
            "trend": ctx.trend,
        }
    if tool_name == "get_project_detail":
        project_id = tool_input.get("project_id")
        return {
            "status": ctx.status_batch.get(project_id),
            "open_risks": ctx.risk_batch.get(project_id, []),
            "open_issues": ctx.issue_batch.get(project_id, []),
        }
    if tool_name == "save_portfolio_report":
        return save_portfolio_report(conn, ctx, tool_input)
    if tool_name == "flag_for_orchestrator":
        conn.execute(
            "INSERT INTO orchestration_log (org_id, event_type, routing_decision) "
            "VALUES (%s, 'portfolio_escalation', %s)",
            (ctx.org_id, _jsonb({"reason": tool_input["reason"], "auto": False})),
        )
        return {"flagged": True}
    raise ValueError(f"unknown tool: {tool_name}")
