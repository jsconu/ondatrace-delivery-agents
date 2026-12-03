"""Data gathering + save functions for the Digest Agent (Phase 31). A digest is a point-in-time,
periodic snapshot (daily/weekly/monthly) of what changed across an org's active projects --
distinct from Portfolio Agent's always-current dashboard rollup, which has no period/cadence
concept. Watermark, not calendar-aligned: `period_start` is the last digest of the SAME
`period_type`'s own `period_end` (or a bootstrap lookback on the first-ever digest of that type),
`period_end` is always "now" -- a documented v1 simplification, the same "prior row as memory"
trick status deltas/portfolio trend already use elsewhere in this codebase.
"""

from __future__ import annotations

from datetime import datetime, timedelta

_BOOTSTRAP_LOOKBACK_DAYS = {"daily": 1, "weekly": 7, "monthly": 30}

TOOL_DEFINITIONS = [
    {
        "name": "save_digest",
        "description": "Save this period's digest narrative. Call exactly once, when done.",
        "input_schema": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
            "required": ["title", "body"],
        },
    },
]


def fetch_last_digest(conn, org_id: str, period_type: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM notifications WHERE org_id = %s AND kind = 'digest' AND period_type = %s "
        "ORDER BY created_at DESC LIMIT 1",
        (org_id, period_type),
    ).fetchone()
    return dict(row) if row else None


def compute_period(period_type: str, last_digest: dict | None, now):
    now_date = now.date() if isinstance(now, datetime) else now
    if last_digest and last_digest.get("period_end"):
        period_start = last_digest["period_end"]
    else:
        period_start = now_date - timedelta(days=_BOOTSTRAP_LOOKBACK_DAYS[period_type])
    return period_start, now_date


def fetch_new_risks_batch(conn, project_ids: list[str], since) -> dict:
    """Risks first detected on or after `since` -- risk_register has no "when closed" timestamp,
    so a "resolved this period" bucket isn't attempted here (don't invent a proxy, same principle
    as status_agent.rubric's own budget-burn-rate TODO)."""
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT * FROM risk_register WHERE project_id = ANY(%s) AND first_detected_date >= %s",
        (project_ids, since),
    ).fetchall()
    batch: dict = {pid: [] for pid in project_ids}
    for row in rows:
        batch.setdefault(str(row["project_id"]), []).append(dict(row))
    return batch


def fetch_new_or_resolved_issues_batch(conn, project_ids: list[str], since) -> dict:
    """Issues either first detected OR resolved on or after `since` -- issue_log (unlike
    risk_register) has a real resolved_at timestamp, so both directions of change are real here."""
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT * FROM issue_log WHERE project_id = ANY(%s) "
        "AND (first_detected_date >= %s OR resolved_at >= %s)",
        (project_ids, since, since),
    ).fetchall()
    batch: dict = {pid: [] for pid in project_ids}
    for row in rows:
        batch.setdefault(str(row["project_id"]), []).append(dict(row))
    return batch


def fetch_status_changes_batch(conn, project_ids: list[str], since) -> dict:
    """{project_id: {"previous": status or None, "current": status}} for every project whose latest
    report in the period differs from the latest one before it (or that had none before). A report
    saved only as a heartbeat repeats the earlier status, so it is not a change."""
    if not project_ids:
        return {}
    current = conn.execute(
        "SELECT DISTINCT ON (project_id) project_id, overall_status FROM status_reports "
        "WHERE project_id = ANY(%s) AND created_at >= %s ORDER BY project_id, created_at DESC",
        (project_ids, since),
    ).fetchall()
    previous = conn.execute(
        "SELECT DISTINCT ON (project_id) project_id, overall_status FROM status_reports "
        "WHERE project_id = ANY(%s) AND created_at < %s ORDER BY project_id, created_at DESC",
        (project_ids, since),
    ).fetchall()
    before = {str(r["project_id"]): r["overall_status"] for r in previous}
    changes = {}
    for r in current:
        pid = str(r["project_id"])
        if before.get(pid) != r["overall_status"]:
            changes[pid] = {"previous": before.get(pid), "current": r["overall_status"]}
    return changes


def has_content(status_changes: dict, new_risks_batch: dict, issues_batch: dict, task_update_batch: dict) -> bool:
    """Whether the period contains anything to report: a status change, a new risk, an issue
    detected or resolved, or a task update. A milestone getting closer is not news by itself."""
    return bool(
        status_changes
        or any(new_risks_batch.values()) or any(issues_batch.values()) or any(task_update_batch.values())
    )


def save_digest(conn, ctx, title: str, body: str) -> dict:
    if ctx.saved:
        return {"error": "digest already saved this run"}
    row = conn.execute(
        "INSERT INTO notifications (org_id, kind, period_type, period_start, period_end, title, body) "
        "VALUES (%s, 'digest', %s, %s, %s, %s, %s) RETURNING id",
        (ctx.org_id, ctx.period_type, ctx.period_start, ctx.period_end, title, body),
    ).fetchone()
    ctx.saved = True
    ctx.notification_id = str(row["id"])
    # Stashed on ctx (Phase 47.4) so run_digest_generation can email the exact saved text after
    # the loop ends, whether this was called by the LLM's own tool call or by the deterministic
    # fallback below -- both paths call save_digest, so both are covered from one place.
    ctx.notification_title = title
    ctx.notification_body = body
    return {"saved": True, "notification_id": ctx.notification_id}


def save_fallback_digest(
    conn, ctx, project_names: dict, status_batch: dict, new_risks_batch: dict,
    new_or_resolved_issues_batch: dict, task_update_batch: dict,
) -> dict:
    """Deterministic fallback -- guarantees exactly one digest notification per
    (org_id, period_type, period_end) regardless of model behavior, same guarantee shape as every
    other agent's fallback-save mechanism."""
    lines = []
    for pid, name in project_names.items():
        status = status_batch.get(pid)
        status_text = status["overall_status"] if status else "no status report"
        n_risks = len(new_risks_batch.get(pid, []))
        n_issues = len(new_or_resolved_issues_batch.get(pid, []))
        n_updates = len(task_update_batch.get(pid, []))
        lines.append(
            f"{name}: {status_text}, {n_risks} new risk(s), {n_issues} issue change(s), "
            f"{n_updates} task update(s)."
        )
    body = "\n".join(lines) if lines else "No active projects this period."
    title = f"{ctx.period_type.capitalize()} digest ({ctx.period_start} to {ctx.period_end})"
    return save_digest(conn, ctx, title, body)


def dispatch_tool_call(conn, ctx, tool_name: str, tool_input: dict) -> dict:
    if tool_name == "save_digest":
        return save_digest(conn, ctx, tool_input["title"], tool_input["body"])
    raise ValueError(f"unknown tool: {tool_name}")
