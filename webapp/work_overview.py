"""Small, deterministic project facts shared by overview pages and copyable reports."""

from datetime import datetime, timezone

from pmo_agents.portfolio_agent.aggregation import DEFAULT_THRESHOLDS, classify_project_staleness
from pmo_agents.portfolio_agent.tools import fetch_latest_status_batch, fetch_tasks_batch
from pmo_agents.status_agent.rubric import DEFAULT_THRESHOLDS as STATUS_THRESHOLDS
from webapp.queries.projects import fetch_milestones_batch, fetch_project_managers_batch

HEALTH_LABELS = {
    "on_track": "On track", "at_risk": "At risk", "off_track": "Off track",
    "insufficient_data": "Not enough information", "stale_no_recent_data": "Needs an update",
}


def project_snapshots(conn, org_id: str, project_ids: list[str], now=None) -> dict[str, dict]:
    """Only shared project metadata and task counts; no source text or AI narrative."""
    if not project_ids:
        return {}
    now = now or datetime.now(timezone.utc)
    projects = conn.execute(
        "SELECT id, project_name, sponsor, target_completion_date FROM projects "
        "WHERE org_id = %s AND id = ANY(%s::uuid[])", (org_id, project_ids),
    ).fetchall()
    ids = [str(p["id"]) for p in projects]
    leads = fetch_project_managers_batch(conn, ids)
    statuses = fetch_latest_status_batch(conn, ids)
    tasks = fetch_tasks_batch(conn, ids)
    milestones = fetch_milestones_batch(conn, ids)
    result = {}
    for project in projects:
        pid = str(project["id"])
        status = statuses.get(pid)
        bucket, meta = classify_project_staleness(status, now, DEFAULT_THRESHOLDS)
        rows = tasks.get(pid, [])
        done = sum(t["status"] in STATUS_THRESHOLDS["task_done_statuses"] for t in rows)
        pending = [m for m in milestones.get(pid, []) if m.get("target_date")
                   and m.get("status") not in STATUS_THRESHOLDS["milestone_done_statuses"]]
        pending.sort(key=lambda m: (m["target_date"], m.get("name") or ""))
        result[pid] = {
            **dict(project), "id": pid, "leads": leads.get(pid, []),
            "bucket": bucket, "health_label": HEALTH_LABELS.get(bucket, "Not analyzed"),
            "analyzed_at": status.get("created_at") if status else None,
            "confidence": status.get("confidence") if status else None,
            "needs_update": bucket in ("stale_no_recent_data", "insufficient_data")
                            or bool(status and status.get("confidence") == "low"),
            "health_reason": "Not analyzed" if not status else
                ("Last analysis is out of date" if meta.get("reason") else ""),
            "done_tasks": done, "total_tasks": len(rows),
            "percent_complete": round(done * 100 / len(rows)) if rows else None,
            "next_milestone": dict(pending[0]) if pending else None,
            "milestones": [dict(m) for m in pending],
        }
    return result
