"""One scan for Today, run by the "Scan now" button and by the worker every 30 minutes.

It runs the checks Today used to offer as three separate buttons -- connections between projects,
sources that disagree, and personal follow-up reviews that have come due -- plus a notice for each
waiting suggestion whose source was edited, removed or withdrawn (source_rechecks.py) -- and asks
every connected tool for a fresh sync, which the worker does within a minute. None of it costs an AI call. Each scan
is recorded in job_runs so Today can say when the last one ran: the worker's as "today_scan", the
button's as "today_scan_manual" -- kept apart so a click never makes a stopped worker look alive to
the health check or the pilot preflight.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from pmo_agents.connectors.tools import mark_connector_sync_pending
from pmo_agents.portfolio_intelligence import personal_follow_ups, source_rechecks
from pmo_agents.portfolio_intelligence.contradictions import (
    detect_proposal_contradictions,
    promote_open_contradictions_to_attention,
)
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings

JOB_NAME = "today_scan"
MANUAL_JOB_NAME = "today_scan_manual"
INTERVAL = timedelta(minutes=30)


def run_checks(conn, org_id: str, now: datetime | None = None) -> dict:
    """The checks themselves, shared by the button and the worker."""
    return {
        "cross_project_findings": refresh_cross_project_findings(conn, org_id),
        "contradictions_found": detect_proposal_contradictions(conn, org_id),
        "contradictions_promoted": promote_open_contradictions_to_attention(conn, org_id),
        "reviews_due": personal_follow_ups.promote_due(conn, org_id, now),
        "source_rechecks": source_rechecks.refresh(conn, org_id)["opened"],
    }


def queue_syncs(conn, org_id: str) -> int:
    """Asks the worker to sync every enabled connector that syncs on a schedule, straight away."""
    rows = conn.execute(
        "SELECT id FROM org_connectors WHERE org_id = %s AND enabled AND category IN ('ppm', 'comms', 'signal')",
        (org_id,),
    ).fetchall()
    for r in rows:
        mark_connector_sync_pending(conn, str(r["id"]))
    return len(rows)


def scan_now(conn, org_id: str) -> dict:
    """What the button does: the checks, fresh syncs, and a job_runs record of it."""
    started = datetime.now(timezone.utc)
    result = {**run_checks(conn, org_id, started), "syncs_requested": queue_syncs(conn, org_id)}
    conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
        "VALUES (%s, %s, %s, 'succeeded', %s, now(), %s::jsonb)",
        (MANUAL_JOB_NAME, org_id, org_id, started, json.dumps(summary(result))),
    )
    return result


def last_scan(conn, org_id: str) -> datetime | None:
    row = conn.execute(
        "SELECT max(finished_at) AS at FROM job_runs WHERE job_name = ANY(%s) AND scope_key = %s AND status = 'succeeded'",
        ([JOB_NAME, MANUAL_JOB_NAME], org_id),
    ).fetchone()
    return row["at"] if row else None


def summary(result: dict) -> dict:
    """The checks' results as plain JSON for job_runs: counts stay counts, lists become their length."""
    return {k: (v if isinstance(v, (int, float, str, bool, type(None))) else len(v) if hasattr(v, "__len__") else str(v))
            for k, v in result.items()}
