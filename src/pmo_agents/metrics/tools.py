"""Custom metrics tracking (Phase 38) -- deterministic CRUD, no judgment call needed, since a human
defines the metric and records its values (mirrors resources/tools.py and budget/tools.py's own
precedent exactly). A metric definition's `target_value`/`direction` are both independently
nullable -- a metric can be pure tracking with neither set (no automatic Status Agent involvement,
see status_agent/agent.py's optional `metric_signals` computation).
"""

from __future__ import annotations


def create_metric_definition(
    conn, project_id: str, name: str, unit: str | None = None,
    target_value: float | None = None, direction: str | None = None,
) -> str:
    row = conn.execute(
        "INSERT INTO metric_definitions (project_id, name, unit, target_value, direction) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (project_id, name, unit, target_value, direction),
    ).fetchone()
    return str(row["id"])


def fetch_metric_definitions(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM metric_definitions WHERE project_id = %s ORDER BY created_at ASC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def create_metric_value(
    conn, metric_id: str, value: float, recorded_date, notes: str | None = None,
) -> str:
    row = conn.execute(
        "INSERT INTO metric_values (metric_id, value, recorded_date, notes) "
        "VALUES (%s, %s, %s, %s) RETURNING id",
        (metric_id, value, recorded_date, notes),
    ).fetchone()
    return str(row["id"])


def fetch_metric_values(conn, metric_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM metric_values WHERE metric_id = %s ORDER BY recorded_date DESC, created_at DESC",
        (metric_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def fetch_metrics_with_latest_values(conn, project_id: str) -> list[dict]:
    """One query -- every metric_definitions row for this project plus its most recent value
    (None if no values recorded yet). Reused by BOTH the Metrics page's summary display and
    status_agent/agent.py's optional at_risk signal computation."""
    rows = conn.execute(
        "SELECT md.id, md.name, md.unit, md.target_value, md.direction, "
        "mv.value AS latest_value, mv.recorded_date AS latest_recorded_date "
        "FROM metric_definitions md "
        "LEFT JOIN LATERAL ("
        "  SELECT value, recorded_date FROM metric_values "
        "  WHERE metric_id = md.id ORDER BY recorded_date DESC, created_at DESC LIMIT 1"
        ") mv ON true "
        "WHERE md.project_id = %s ORDER BY md.created_at ASC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]
