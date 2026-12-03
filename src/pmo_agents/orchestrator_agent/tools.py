"""DB-facing helpers for Orchestrator: logging every routing decision to orchestration_log (the
piece the doc calls out as most likely to need troubleshooting once real usage starts), and the
before/after open-high-severity-risk-key fetches that let resolve_conflict distinguish a
genuinely new risk from one Status already had the chance to reflect.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from psycopg.types.json import Jsonb

_HIGH_SEVERITIES = ("high", "critical")


def _json_default(o):
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    return str(o)


def _jsonb(value) -> Jsonb:
    return Jsonb(value, dumps=lambda v: json.dumps(v, default=_json_default))


def log_decision(
    conn, org_id: str, event_type: str, routing_decision: dict,
    conflict_detected: bool = False, resolution: dict | None = None,
) -> None:
    conn.execute(
        "INSERT INTO orchestration_log (org_id, event_type, routing_decision, conflict_detected, resolution) "
        "VALUES (%s, %s, %s, %s, %s)",
        (org_id, event_type, _jsonb(routing_decision), conflict_detected, _jsonb(resolution or {})),
    )


def fetch_open_high_severity_risk_keys(conn, project_id: str) -> set[str]:
    # Also fetches customer_facing risks regardless of severity tier (PM-interview-calibrated,
    # 2026-09-01: customer impact overrides severity in real triage/escalation judgment) -- the
    # function name stays as-is (kept unchanged rather than rippled through both call sites in
    # agent.py::run_scheduled_cycle) even though it now fetches a slightly broader set than "high
    # severity" alone.
    rows = conn.execute(
        "SELECT risk_key FROM risk_register WHERE project_id = %s AND still_open = true "
        "AND (severity = ANY(%s) OR customer_facing = true)",
        (project_id, list(_HIGH_SEVERITIES)),
    ).fetchall()
    return {row["risk_key"] for row in rows}


def fetch_open_high_severity_risks(conn, project_id: str) -> list[dict]:
    # See fetch_open_high_severity_risk_keys's comment -- same broadened WHERE clause.
    rows = conn.execute(
        "SELECT * FROM risk_register WHERE project_id = %s AND still_open = true "
        "AND (severity = ANY(%s) OR customer_facing = true)",
        (project_id, list(_HIGH_SEVERITIES)),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_open_high_severity_issue_keys(conn, project_id: str) -> set[str]:
    """Mirrors fetch_open_high_severity_risk_keys exactly, against issue_log (PM-interview-
    calibrated split, 2026-09-01: dependency_chain/ownerless/technical_debt/reopened_work are now
    issues, not risks) -- status='open' takes the place of still_open=true."""
    rows = conn.execute(
        "SELECT issue_key FROM issue_log WHERE project_id = %s AND status = 'open' "
        "AND (severity = ANY(%s) OR customer_facing = true)",
        (project_id, list(_HIGH_SEVERITIES)),
    ).fetchall()
    return {row["issue_key"] for row in rows}


def fetch_open_high_severity_issues(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM issue_log WHERE project_id = %s AND status = 'open' "
        "AND (severity = ANY(%s) OR customer_facing = true)",
        (project_id, list(_HIGH_SEVERITIES)),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_nearest_upcoming_milestone_days(conn, project_id: str, now, config: dict) -> int | None:
    """Days until the nearest upcoming, not-yet-done milestone -- None if there are none. This is
    Orchestrator's first-ever read of project_milestones (PM-interview-calibrated, 2026-09-01:
    "risk tolerance tightens near launch" -- Risk Agent has a deliberate boundary against reading
    project_milestones directly, so Orchestrator gathers this and passes it into run_risk_scan).
    Reuses Status Agent's own milestone_done_statuses default (imported, not duplicated) so "done"
    means the same thing in both places. Only considers target_date >= today -- an already-overdue
    milestone is Status Agent's off_track domain, not this feature's "before the deadline hits"
    anticipatory signal."""
    from pmo_agents.status_agent.rubric import DEFAULT_THRESHOLDS as STATUS_DEFAULTS
    from pmo_agents.status_agent.rubric import as_date

    now_date = as_date(now)
    rows = conn.execute(
        "SELECT target_date, status FROM project_milestones WHERE project_id = %s "
        "AND target_date IS NOT NULL AND target_date >= %s",
        (project_id, now_date),
    ).fetchall()
    done_statuses = config.get("milestone_done_statuses", STATUS_DEFAULTS.get("milestone_done_statuses", ["completed", "done"]))
    upcoming = [r["target_date"] for r in rows if r["status"] not in done_statuses]
    if not upcoming:
        return None
    return (min(upcoming) - now_date).days


def fetch_nearest_upcoming_milestone(conn, project_id: str, now, config: dict) -> dict | None:
    """Richer sibling of fetch_nearest_upcoming_milestone_days (Phase 31) -- returns the milestone's
    own id/name/target_date, not just an integer day count, for notifications.tools functions that
    need to attribute an alert to a specific milestone. The existing days-only function is left
    completely unchanged (other callers/tests depend on its exact int-or-None return) rather than
    risk breaking it for a shape only this call site needs."""
    from pmo_agents.status_agent.rubric import DEFAULT_THRESHOLDS as STATUS_DEFAULTS
    from pmo_agents.status_agent.rubric import as_date

    now_date = as_date(now)
    rows = conn.execute(
        "SELECT id, name, target_date, status FROM project_milestones WHERE project_id = %s "
        "AND target_date IS NOT NULL AND target_date >= %s",
        (project_id, now_date),
    ).fetchall()
    done_statuses = config.get("milestone_done_statuses", STATUS_DEFAULTS.get("milestone_done_statuses", ["completed", "done"]))
    upcoming = [r for r in rows if r["status"] not in done_statuses]
    if not upcoming:
        return None
    nearest = min(upcoming, key=lambda r: r["target_date"])
    return {"id": str(nearest["id"]), "name": nearest["name"], "target_date": nearest["target_date"]}


def fetch_project_comms_settings(conn, project_id: str) -> dict:
    """A project's own explicit cadence/audience override (set from the webapp's per-project
    Reports & Comms page) -- both nullable, meaning "no override, fall back to the influence-based
    org default" for cadence_days and "internal_team" for the audience."""
    row = conn.execute(
        "SELECT comms_cadence_days, comms_default_audience FROM projects WHERE id = %s", (project_id,),
    ).fetchone()
    return dict(row) if row else {"comms_cadence_days": None, "comms_default_audience": None}


def fetch_last_org_level_comms_draft_at(conn, org_id: str):
    """Mirrors fetch_last_comms_draft_at, scoped to org-level (project_id IS NULL) drafts only --
    the watermark the portfolio-level cadence check is against."""
    row = conn.execute(
        "SELECT created_at FROM comms_drafts WHERE org_id = %s AND project_id IS NULL "
        "ORDER BY created_at DESC LIMIT 1",
        (org_id,),
    ).fetchone()
    return row["created_at"] if row else None


def fetch_last_comms_draft_at(conn, project_id: str):
    """Most recent comms_drafts row for this project, any audience -- the "have we said anything
    to this project lately at all" watermark influence-driven cadence (Phase 32) is checked
    against. None if this project has never had a draft."""
    row = conn.execute(
        "SELECT created_at FROM comms_drafts WHERE project_id = %s ORDER BY created_at DESC LIMIT 1",
        (project_id,),
    ).fetchone()
    return row["created_at"] if row else None


def has_unreviewed_comms_draft(conn, project_id: str, audience: str) -> bool:
    """A draft for this project and audience is still waiting on a human. The background worker
    never adds another on top of it: a project that stays at risk would otherwise pile up a
    near-identical draft for someone to wade through every day."""
    row = conn.execute(
        "SELECT 1 FROM comms_drafts WHERE project_id = %s AND audience = %s AND approval_status = 'draft' LIMIT 1",
        (project_id, audience),
    ).fetchone()
    return row is not None


def has_unreviewed_org_comms_draft(conn, org_id: str, audience: str) -> bool:
    """Like has_unreviewed_comms_draft, for the org-level (portfolio) drafts that belong to no project."""
    row = conn.execute(
        "SELECT 1 FROM comms_drafts WHERE org_id = %s AND project_id IS NULL AND audience = %s "
        "AND approval_status = 'draft' LIMIT 1",
        (org_id, audience),
    ).fetchone()
    return row is not None
