"""Seeding helpers for Status Agent tests. No agent yet writes tasks/project_milestones/
task_updates/comms_log, so tests seed this data directly via SQL. Every timestamp parameter is
explicit (never relies on now()-style column defaults), since tests need to simulate "N days ago."
"""

from __future__ import annotations

from psycopg.types.json import Jsonb


def seed_milestone(conn, project_id, name, target_date=None, owner=None, status="planned") -> str:
    row = conn.execute(
        "INSERT INTO project_milestones (project_id, name, target_date, owner, status) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (project_id, name, target_date, owner, status),
    ).fetchone()
    return str(row["id"])


def seed_task(
    conn, project_id, title, owner=None, status="not_started", due_date=None,
    planned_start_date=None, created_at=None,
) -> str:
    if created_at is None:
        row = conn.execute(
            "INSERT INTO tasks (project_id, title, owner, status, due_date, planned_start_date) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id",
            (project_id, title, owner, status, due_date, planned_start_date),
        ).fetchone()
    else:
        row = conn.execute(
            "INSERT INTO tasks (project_id, title, owner, status, due_date, planned_start_date, "
            "created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (project_id, title, owner, status, due_date, planned_start_date, created_at, created_at),
        ).fetchone()
    return str(row["id"])


def seed_task_update(conn, task_id, update_text, source="manual", created_at=None) -> str:
    if created_at is None:
        row = conn.execute(
            "INSERT INTO task_updates (task_id, update_text, source) VALUES (%s, %s, %s) RETURNING id",
            (task_id, update_text, source),
        ).fetchone()
    else:
        row = conn.execute(
            "INSERT INTO task_updates (task_id, update_text, source, created_at) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (task_id, update_text, source, created_at),
        ).fetchone()
    return str(row["id"])


def seed_comms(conn, project_id, body, author=None, source="email", created_at=None) -> str:
    if created_at is None:
        row = conn.execute(
            "INSERT INTO comms_log (project_id, source, author, body) VALUES (%s, %s, %s, %s) RETURNING id",
            (project_id, source, author, body),
        ).fetchone()
    else:
        row = conn.execute(
            "INSERT INTO comms_log (project_id, source, author, body, created_at) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (project_id, source, author, body, created_at),
        ).fetchone()
    return str(row["id"])


def seed_status_report(
    conn, project_id, overall_status, milestone_status=None, accomplishments=None,
    blockers=None, stale_items=None, status_citations=None, narrative_summary="",
    confidence="normal", created_at=None,
) -> str:
    cols = (
        "project_id, overall_status, milestone_status, accomplishments, blockers, "
        "stale_items, status_citations, narrative_summary, confidence"
    )
    values = (
        project_id, overall_status, Jsonb(milestone_status or []), Jsonb(accomplishments or []),
        Jsonb(blockers or []), Jsonb(stale_items or []), Jsonb(status_citations or []),
        narrative_summary, confidence,
    )
    if created_at is None:
        row = conn.execute(
            f"INSERT INTO status_reports ({cols}) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            values,
        ).fetchone()
    else:
        row = conn.execute(
            f"INSERT INTO status_reports ({cols}, created_at) "
            f"VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
            values + (created_at,),
        ).fetchone()
    return str(row["id"])
