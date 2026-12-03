"""Seeding helpers for Comms Agent tests. Reuses risk_agent.tools.upsert_risk_from_candidate/
upsert_issue_from_candidate directly to seed risk_register/issue_log fixture rows, matching this
project's established cross-agent fixture-reuse norm, rather than duplicating the upsert SQL.
"""

from __future__ import annotations

from psycopg.types.json import Jsonb

from pmo_agents.risk_agent.tools import upsert_issue_from_candidate, upsert_risk_from_candidate


def seed_status_report_row(
    conn, project_id, overall_status: str = "off_track", narrative_summary: str = "Status narrative"
) -> str:
    row = conn.execute(
        "INSERT INTO status_reports (project_id, overall_status, narrative_summary) "
        "VALUES (%s, %s, %s) RETURNING id",
        (project_id, overall_status, narrative_summary),
    ).fetchone()
    return str(row["id"])


def seed_risk_register_row(
    conn, project_id, risk_key: str = "risk1", severity: str = "high", still_open: bool = True,
    risk_description: str = "A risk",
) -> str:
    candidate = {
        "risk_description": risk_description,
        "category": "schedule",
        "severity": severity,
        "evidence": [{"note": "seed"}],
    }
    risk_id = upsert_risk_from_candidate(conn, project_id, risk_key, candidate, suggested_action=None)
    if not still_open:
        conn.execute("UPDATE risk_register SET still_open = false WHERE id = %s", (risk_id,))
    return risk_id


def seed_issue_log_row(
    conn, project_id, issue_key: str = "issue1", severity: str = "high", status: str = "open",
    issue_description: str = "An issue",
) -> str:
    candidate = {
        "risk_description": issue_description,
        "category": "schedule",
        "severity": severity,
        "evidence": [{"note": "seed"}],
    }
    issue_id = upsert_issue_from_candidate(conn, project_id, issue_key, candidate, suggested_action=None)
    if status != "open":
        conn.execute("UPDATE issue_log SET status = %s WHERE id = %s", (status, issue_id))
    return issue_id


def seed_comms_draft(
    conn, project_id=None, org_id=None, audience: str = "internal_team",
    draft_text: str = "A draft.", approval_status: str = "draft", source_refs: list | None = None,
) -> str:
    row = conn.execute(
        "INSERT INTO comms_drafts (project_id, org_id, audience, draft_text, approval_status, source_refs) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
        (project_id, org_id, audience, draft_text, approval_status, Jsonb(source_refs or [])),
    ).fetchone()
    return str(row["id"])
