"""First-class, append-only decision records.

A later decision supersedes an earlier one rather than rewriting history. This preserves who
decided what, when, why, against which evidence and with what expected time/budget/scope effects.
"""

from __future__ import annotations

import json


def create_decision(
    conn,
    *,
    org_id: str,
    decision_text: str,
    project_id: str | None = None,
    decision_key: str | None = None,
    rationale: str | None = None,
    actor: str | None = None,
    actor_role: str | None = None,
    evidence_refs: list | None = None,
    linked_change_proposal_ids: list | None = None,
    impact_time: dict | None = None,
    impact_budget: dict | None = None,
    impact_scope: dict | None = None,
    supersedes_id: str | None = None,
    status: str = "active",
) -> str:
    if status not in {"proposed", "active", "superseded", "withdrawn"}:
        raise ValueError("invalid decision status")
    if supersedes_id is not None:
        conn.execute(
            "UPDATE decision_records SET status = 'superseded' "
            "WHERE id = %s AND org_id = %s AND status = 'active'",
            (supersedes_id, org_id),
        )
    row = conn.execute(
        """
        INSERT INTO decision_records (
          org_id, project_id, decision_key, decision_text, rationale, actor, actor_role,
          decided_at, status, evidence_refs, linked_change_proposal_ids,
          impact_time, impact_budget, impact_scope, supersedes_id
        )
        VALUES (
          %s, %s, %s, %s, %s, %s, %s,
          CASE WHEN %s = 'active' THEN now() ELSE NULL END, %s,
          %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb, %s
        )
        RETURNING id
        """,
        (
            org_id, project_id, decision_key, decision_text, rationale, actor, actor_role,
            status, status, json.dumps(evidence_refs or []), json.dumps(linked_change_proposal_ids or []),
            json.dumps(impact_time or {}), json.dumps(impact_budget or {}), json.dumps(impact_scope or {}),
            supersedes_id,
        ),
    ).fetchone()
    return str(row["id"])


def fetch_active_decisions(conn, org_id: str, project_id: str | None = None) -> list[dict]:
    if project_id is None:
        rows = conn.execute(
            "SELECT * FROM decision_records WHERE org_id = %s AND status = 'active' "
            "ORDER BY decided_at DESC NULLS LAST, created_at DESC",
            (org_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM decision_records WHERE org_id = %s AND project_id = %s "
            "AND status = 'active' ORDER BY decided_at DESC NULLS LAST, created_at DESC",
            (org_id, project_id),
        ).fetchall()
    return [dict(r) for r in rows]
