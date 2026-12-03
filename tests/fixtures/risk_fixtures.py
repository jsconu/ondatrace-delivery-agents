"""Seeding helpers specific to Risk Agent tests. Reuses seed_task/seed_task_update/seed_comms/
seed_status_report directly from status_fixtures.py rather than duplicating them.
"""

from __future__ import annotations

from psycopg.types.json import Jsonb


def seed_task_dependency(conn, task_id, depends_on_task_id) -> str:
    row = conn.execute(
        "INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s) RETURNING id",
        (task_id, depends_on_task_id),
    ).fetchone()
    return str(row["id"])


def mark_task_reopened(conn, task_id) -> None:
    """Sets a task done then back to in_progress, to exercise the reopened_count trigger."""
    conn.execute("UPDATE tasks SET status = 'done' WHERE id = %s", (task_id,))
    conn.execute("UPDATE tasks SET status = 'in_progress' WHERE id = %s", (task_id,))


def set_known_risks(conn, project_id, risks: list[dict]) -> None:
    conn.execute("UPDATE projects SET known_risks = %s WHERE id = %s", (Jsonb(risks), project_id))
