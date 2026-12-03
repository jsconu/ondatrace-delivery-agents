"""Reads over the background worker's own job_runs table (Phase C: controls and visibility) --
the Owner-facing "what has automation done for my org" view and the operator-facing "what has the
worker done across every org" view. Both are read-only; every write to job_runs stays the worker's
own (pmo_agents.worker.runner), never this app.
"""

from __future__ import annotations


def fetch_recent_job_runs_for_org(conn, org_id: str, limit: int = 20) -> list[dict]:
    """One org's own recent activity, newest first -- what an Owner sees on their org's automation
    settings page."""
    rows = conn.execute(
        "SELECT job_name, scope_key, status, started_at, finished_at, error "
        "FROM job_runs WHERE org_id = %s ORDER BY started_at DESC LIMIT %s",
        (org_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_recent_job_runs(conn, status: str | None = None, org_id: str | None = None, limit: int = 100) -> list[dict]:
    """Across every org -- the operator jobs page's main table. job_runs.org_id is NULL for the
    global maintenance jobs (cleanup/pruning), hence the LEFT JOIN rather than an inner one."""
    query = (
        "SELECT jr.job_name, jr.scope_key, jr.status, jr.started_at, jr.finished_at, jr.error, "
        "jr.org_id, o.name AS org_name FROM job_runs jr LEFT JOIN orgs o ON o.id = jr.org_id"
    )
    clauses, params = [], []
    if status:
        clauses.append("jr.status = %s")
        params.append(status)
    if org_id:
        clauses.append("jr.org_id = %s")
        params.append(org_id)
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY jr.started_at DESC LIMIT %s"
    params.append(limit)
    rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def fetch_job_run_failure_counts(conn, since_hours: int = 24) -> list[dict]:
    """Failures per job in the last `since_hours` hours, worst first -- the thing an operator
    glancing at the jobs page needs to see before anything else."""
    rows = conn.execute(
        "SELECT job_name, count(*) AS failures FROM job_runs "
        "WHERE status = 'failed' AND started_at > now() - (%s * interval '1 hour') "
        "GROUP BY job_name ORDER BY failures DESC",
        (since_hours,),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_automation_status_by_org(conn) -> list[dict]:
    """Every org's automation switch, timezone and pilot flag -- which orgs are actually live on
    the worker, at a glance, for the operator page's summary table."""
    rows = conn.execute(
        "SELECT id, name, automation_enabled, timezone, is_pilot FROM orgs ORDER BY name"
    ).fetchall()
    return [dict(r) for r in rows]
