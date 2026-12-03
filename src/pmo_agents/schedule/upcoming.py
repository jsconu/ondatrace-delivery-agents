"""A project manager's next 14 days on Today: work that is overdue, due soon, or newly slipped
across their projects. Only work lines count (a phase or deliverable takes its dates from them),
and finished or cancelled work is left out. Each line says whether it is hidden critical work
(plan_home.is_hidden_critical), so Today can tag it there instead of listing it twice."""

from __future__ import annotations

from datetime import date, timedelta

from pmo_agents.schedule.hierarchy import CLOSED_STATUSES
from pmo_agents.schedule.plan_home import is_hidden_critical

_COLUMNS = "t.id, t.title, t.owner, t.status, t.due_date, t.project_id, p.project_name, t.only_in_ondatrace, t.critical_path"


def fetch_upcoming_work(conn, project_ids: list[str], today: date, days: int = 14, slipped_within: int = 7) -> dict:
    if not project_ids:
        return {"overdue": [], "due_soon": [], "slipped": []}
    rows = conn.execute(
        f"""
        SELECT {_COLUMNS}
        FROM tasks t JOIN projects p ON p.id = t.project_id
        WHERE t.project_id = ANY(%s::uuid[])
          AND t.due_date IS NOT NULL AND t.due_date <= %s
          AND coalesce(t.status, '') <> ALL(%s)
          AND NOT EXISTS (SELECT 1 FROM tasks c WHERE c.parent_task_id = t.id)
        ORDER BY t.due_date, lower(t.title)
        """,
        (project_ids, today + timedelta(days=days), list(CLOSED_STATUSES)),
    ).fetchall()
    overdue = [_line(r) for r in rows if r["due_date"] < today]
    due_soon = [_line(r) for r in rows if r["due_date"] >= today]

    slipped_rows = conn.execute(
        f"""
        SELECT DISTINCT ON (l.task_id) {_COLUMNS}, l.previous_value, l.new_value
        FROM task_update_log l
        JOIN tasks t ON t.id = l.task_id
        JOIN projects p ON p.id = t.project_id
        WHERE l.project_id = ANY(%s::uuid[]) AND l.field = 'due_date'
          AND l.status IN ('auto_applied', 'approved')
          AND coalesce(l.reviewed_at, l.created_at) >= %s
          AND coalesce(t.status, '') <> ALL(%s)
        ORDER BY l.task_id, coalesce(l.reviewed_at, l.created_at) DESC
        """,
        (project_ids, today - timedelta(days=slipped_within), list(CLOSED_STATUSES)),
    ).fetchall()
    slipped = []
    for r in slipped_rows:
        before, after = _as_date(r["previous_value"]), _as_date(r["new_value"])
        if before and after and after > before:
            slipped.append({**_line(r), "was": before, "slip_days": (after - before).days})
    slipped.sort(key=lambda x: (-x["slip_days"], x["title"].lower()))
    return {"overdue": overdue, "due_soon": due_soon, "slipped": slipped}


def listed_task_ids(upcoming: dict | None) -> set[str]:
    """Every task a next-14-days result already shows."""
    return {t["id"] for bucket in (upcoming or {}).values() for t in bucket}


def _line(r) -> dict:
    return {
        "id": str(r["id"]), "title": r["title"] or "(untitled task)", "owner": r["owner"],
        "status": r["status"] or "not_started", "due_date": r["due_date"],
        "project_id": str(r["project_id"]), "project_name": r["project_name"],
        "hidden_critical": is_hidden_critical(dict(r)),
    }


def _as_date(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None
