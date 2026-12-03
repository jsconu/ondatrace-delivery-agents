"""Budget/actuals tracking (Phase 37) -- deterministic CRUD + spend math, no judgment call needed
(mirrors resources/tools.py's own precedent exactly). Two spend sources, confirmed with the user:
hours logged (time_entries, reused by import) x an org-wide default hourly rate (there's no stable
per-person identity anywhere in this schema to hang a real per-person rate off of -- person_name is
free text, not an FK) + direct non-labor expense_entries. projects.budget_amount is a new, separate,
structured numeric cap -- Intake's own projects.budget_estimate stays untouched, unstructured charter
free text (e.g. "$100k-150k"), never parsed as a comparison target.
"""

from __future__ import annotations

from pmo_agents.resources.tools import fetch_time_entries


def create_expense_entry(conn, project_id: str, description: str, amount: float, entry_date) -> str:
    row = conn.execute(
        "INSERT INTO expense_entries (project_id, description, amount, entry_date) "
        "VALUES (%s, %s, %s, %s) RETURNING id",
        (project_id, description, amount, entry_date),
    ).fetchone()
    return str(row["id"])


def fetch_expense_entries(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM expense_entries WHERE project_id = %s ORDER BY entry_date DESC",
        (project_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def set_budget_amount(conn, project_id: str, budget_amount: float | None) -> dict:
    conn.execute(
        "UPDATE projects SET budget_amount = %s WHERE id = %s", (budget_amount, project_id),
    )
    return {"updated": True}


def fetch_budget_amounts_batch(conn, project_ids: list[str]) -> dict[str, float | None]:
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT id, budget_amount FROM projects WHERE id = ANY(%s)", (project_ids,),
    ).fetchall()
    result = {pid: None for pid in project_ids}
    for row in rows:
        amount = row["budget_amount"]
        result[str(row["id"])] = float(amount) if amount is not None else None
    return result


def fetch_actual_spend(conn, project_id: str, hourly_rate: float) -> dict:
    """Reuses resources.tools.fetch_time_entries directly (reuse by import, not duplicated) for
    labor cost; expense_entries for the rest. Returns total_hours/labor_cost/expense_cost/total_spend."""
    time_entries = fetch_time_entries(conn, project_id)
    total_hours = sum(float(t["hours"]) for t in time_entries)
    labor_cost = total_hours * hourly_rate

    expense_rows = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) AS total FROM expense_entries WHERE project_id = %s",
        (project_id,),
    ).fetchone()
    expense_cost = float(expense_rows["total"])

    return {
        "total_hours": total_hours,
        "labor_cost": labor_cost,
        "expense_cost": expense_cost,
        "total_spend": labor_cost + expense_cost,
    }


def fetch_actual_spend_batch(conn, project_ids: list[str], hourly_rate: float) -> dict[str, dict]:
    """Batched -- one query for all time_entries + one for all expense_entries across
    project_ids, grouped in Python, matching Portfolio's own established no-per-project-loops
    convention (fetch_tasks_batch/fetch_open_risks_batch etc.)."""
    if not project_ids:
        return {}

    hours_by_project: dict[str, float] = {pid: 0.0 for pid in project_ids}
    time_rows = conn.execute(
        "SELECT project_id, COALESCE(SUM(hours), 0) AS total_hours FROM time_entries "
        "WHERE project_id = ANY(%s) GROUP BY project_id",
        (project_ids,),
    ).fetchall()
    for row in time_rows:
        hours_by_project[str(row["project_id"])] = float(row["total_hours"])

    expense_by_project: dict[str, float] = {pid: 0.0 for pid in project_ids}
    expense_rows = conn.execute(
        "SELECT project_id, COALESCE(SUM(amount), 0) AS total_amount FROM expense_entries "
        "WHERE project_id = ANY(%s) GROUP BY project_id",
        (project_ids,),
    ).fetchall()
    for row in expense_rows:
        expense_by_project[str(row["project_id"])] = float(row["total_amount"])

    result = {}
    for pid in project_ids:
        total_hours = hours_by_project[pid]
        labor_cost = total_hours * hourly_rate
        expense_cost = expense_by_project[pid]
        result[pid] = {
            "total_hours": total_hours,
            "labor_cost": labor_cost,
            "expense_cost": expense_cost,
            "total_spend": labor_cost + expense_cost,
        }
    return result
