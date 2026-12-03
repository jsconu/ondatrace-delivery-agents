"""Resumable Intake conversation state, backed by intake_sessions. All state needed to continue a
conversation lives here between calls — nothing is held only in process memory, which is what
makes a mid-intake exit-and-return possible.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import psycopg
from psycopg.types.json import Jsonb


@dataclass
class IntakeSession:
    id: str
    project_id: str
    org_id: str
    status: str
    transcript: list[dict] = field(default_factory=list)
    extracted_state: dict = field(default_factory=dict)
    pending_field: str | None = None
    contradictions: list[dict] = field(default_factory=list)
    open_questions: list[dict] = field(default_factory=list)
    quick_replies: list[str] = field(default_factory=list)


def _from_row(row: dict) -> IntakeSession:
    return IntakeSession(
        id=str(row["id"]),
        project_id=str(row["project_id"]),
        org_id=str(row["org_id"]),
        status=row["status"],
        transcript=row["transcript"],
        extracted_state=row["extracted_state"],
        pending_field=row["pending_field"],
        contradictions=row["contradictions"],
        open_questions=row["open_questions"],
        quick_replies=row["quick_replies"],
    )


def load_or_create(
    conn: psycopg.Connection, org_id: str, project_id: str | None = None
) -> IntakeSession:
    if project_id is not None:
        row = conn.execute(
            "SELECT * FROM intake_sessions WHERE project_id = %s", (project_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"no intake session found for project {project_id}")
        return _from_row(row)

    from pmo_agents.billing.lite_store import check_lite_write
    from pmo_agents.billing.lite_policy import LiteCapability
    lite_decision = check_lite_write(conn, org_id, LiteCapability.CREATE_PROJECT)
    if lite_decision is not None and not lite_decision.allowed:
        raise ValueError(lite_decision.reason)

    project_row = conn.execute(
        "INSERT INTO projects (org_id) VALUES (%s) RETURNING id", (org_id,)
    ).fetchone()
    new_project_id = project_row["id"]
    session_row = conn.execute(
        "INSERT INTO intake_sessions (project_id, org_id) VALUES (%s, %s) RETURNING *",
        (new_project_id, org_id),
    ).fetchone()
    return _from_row(session_row)


def persist(conn: psycopg.Connection, session: IntakeSession) -> None:
    conn.execute(
        "UPDATE intake_sessions SET status = %s, transcript = %s, extracted_state = %s, "
        "pending_field = %s, contradictions = %s, open_questions = %s, quick_replies = %s WHERE id = %s",
        (
            session.status,
            Jsonb(session.transcript),
            Jsonb(session.extracted_state),
            session.pending_field,
            Jsonb(session.contradictions),
            Jsonb(session.open_questions),
            Jsonb(session.quick_replies),
            session.id,
        ),
    )
