"""Seeding helpers for Portfolio Agent tests. Everything else (tasks, status reports, risk rows)
reuses status_fixtures.seed_task/seed_status_report and risk_agent.tools.upsert_risk_from_candidate
directly, called across multiple project ids -- the established cross-agent fixture-reuse norm.
"""

from __future__ import annotations

from psycopg.types.json import Jsonb


def seed_project(conn, org_id, project_name: str, status: str = "finalized") -> str:
    row = conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, %s) RETURNING id",
        (org_id, project_name, status),
    ).fetchone()
    return str(row["id"])


def seed_portfolio_report_row(
    conn, org_id, portfolio_health=None, top_risks=None, budget_rollup=None,
    attention_needed=None, trend: str = "baseline", created_at=None,
) -> str:
    cols = "org_id, portfolio_health, top_risks, budget_rollup, attention_needed, trend"
    values = (
        org_id, Jsonb(portfolio_health or {}), Jsonb(top_risks or []),
        Jsonb(budget_rollup or {}), Jsonb(attention_needed or []), trend,
    )
    if created_at is None:
        row = conn.execute(
            f"INSERT INTO portfolio_reports ({cols}) VALUES (%s,%s,%s,%s,%s,%s) RETURNING id", values
        ).fetchone()
    else:
        row = conn.execute(
            f"INSERT INTO portfolio_reports ({cols}, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            values + (created_at,),
        ).fetchone()
    return str(row["id"])
