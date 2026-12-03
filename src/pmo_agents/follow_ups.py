"""Bounded follow-up scheduling for findings that depend on future evidence."""

from __future__ import annotations

import json
from datetime import datetime


def schedule_follow_up(
    conn,
    *,
    org_id: str,
    entity_type: str,
    reason: str,
    project_id: str | None = None,
    entity_id: str | None = None,
    review_at: datetime | None = None,
    trigger_type: str = "time",
    evidence_refs: list | None = None,
    created_by: str = "agent",
) -> str:
    if trigger_type not in {"time", "source_change", "manual"}:
        raise ValueError("invalid trigger_type")
    if trigger_type == "time" and review_at is None:
        raise ValueError("time follow-ups require review_at")
    row = conn.execute(
        """
        INSERT INTO follow_up_reviews (
          org_id, project_id, entity_type, entity_id, review_at, trigger_type,
          reason, evidence_refs, created_by
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
        RETURNING id
        """,
        (
            org_id, project_id, entity_type, entity_id, review_at, trigger_type,
            reason, json.dumps(evidence_refs or []), created_by,
        ),
    ).fetchone()
    return str(row["id"])


def fetch_due_follow_ups(conn, now: datetime, org_id: str | None = None) -> list[dict]:
    rows = conn.execute(
        """
        UPDATE follow_up_reviews
        SET status = 'due'
        WHERE status = 'scheduled' AND trigger_type = 'time' AND review_at <= %s
          AND (%s::uuid IS NULL OR org_id = %s)
        RETURNING *
        """,
        (now, org_id, org_id),
    ).fetchall()
    return [dict(r) for r in rows]


def complete_follow_up(conn, follow_up_id: str) -> None:
    conn.execute(
        "UPDATE follow_up_reviews SET status = 'completed', completed_at = now() "
        "WHERE id = %s AND status IN ('scheduled', 'due')",
        (follow_up_id,),
    )

