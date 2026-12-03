"""The only webapp write path into tasks/task_dependencies/project_milestones (Phase 28). Not
styled as an "agent" package -- deterministic CRUD with no judgment call needed, since a human
filled out the creation form (mirrors connectors/'s own precedent). Read paths are deliberately NOT
duplicated here -- callers reuse risk_agent.tools.fetch_tasks/fetch_dependencies and
status_agent.tools.fetch_milestones directly.
"""

from __future__ import annotations

from pmo_agents.schedule.hierarchy import can_set_parent
from pmo_agents.schedule.sources import record_task_source


def create_task(
    conn, project_id: str, title: str, owner: str | None = None, status: str = "not_started",
    due_date=None, planned_start_date=None, backlog_item_id: str | None = None,
    parent_task_id: str | None = None, only_in_ondatrace: bool = False, from_suggestion: bool = False,
) -> str:
    """Creates a task added in Ondatrace, by a person or an accepted proposal (from_suggestion), and
    records that as its source. Only a person's own lines can later merge with a tool's task
    (plan_home.claim_ondatrace_task). parent_task_id must already be a checked parent in this project
    (see set_task_parent); callers taking it from a form go through set_task_parent instead."""
    row = conn.execute(
        "INSERT INTO tasks (project_id, title, owner, status, due_date, planned_start_date, backlog_item_id, "
        "parent_task_id, only_in_ondatrace) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (project_id, title, owner, status, due_date, planned_start_date, backlog_item_id, parent_task_id, only_in_ondatrace),
    ).fetchone()
    task_id = str(row["id"])
    record_task_source(
        conn, task_id, "ondatrace", "Added in Ondatrace", external_id="accepted" if from_suggestion else "created",
        fields=["title"],
    )
    return task_id


def fetch_schedule_tasks(conn, project_id: str) -> list[dict]:
    """Every task in a project with its parent link, for the layered schedule."""
    rows = conn.execute(
        "SELECT id, project_id, parent_task_id, title, owner, status, planned_start_date, due_date, external_source, external_id, "
        "only_in_ondatrace, critical_path, hidden_from_user_ids, hidden_from_teams "
        "FROM tasks WHERE project_id = %s",
        (project_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def set_task_parent(conn, project_id: str, task_id: str, parent_id: str | None) -> dict:
    """Move a line under another line in the same project (or to the top with parent_id None).
    Refuses cycles and anything deeper than three levels; returns {"updated": bool, "error"?}."""
    tasks = fetch_schedule_tasks(conn, project_id)
    if task_id not in {str(t["id"]) for t in tasks}:
        return {"updated": False, "error": "That line isn't in this project."}
    problem = can_set_parent(tasks, task_id, parent_id or None)
    if problem:
        return {"updated": False, "error": problem}
    conn.execute(
        "UPDATE tasks SET parent_task_id = %s WHERE id = %s AND project_id = %s",
        (parent_id or None, task_id, project_id),
    )
    return {"updated": True}


def create_tasks_bulk(conn, project_id: str, rows: list[dict], only_in_ondatrace: bool = False) -> int:
    """rows: [{"title", "owner", "status", "planned_start_date", "due_date"}, ...] -- dates
    already parsed to date objects (or None) by the caller, mirroring create_task's own
    already-parsed-date convention. A row with a blank/whitespace-only title is silently skipped
    (an unused blank row from the bulk-entry table, not an error) -- returns the count of tasks
    actually created."""
    created = 0
    for row in rows:
        title = (row.get("title") or "").strip()
        if not title:
            continue
        create_task(
            conn, project_id, title, owner=(row.get("owner") or "").strip() or None,
            status=row.get("status") or "not_started",
            planned_start_date=row.get("planned_start_date"), due_date=row.get("due_date"),
            only_in_ondatrace=only_in_ondatrace,
        )
        created += 1
    return created


def create_milestone(
    conn, project_id: str, name: str, target_date=None, owner: str | None = None,
    status: str = "planned",
) -> str:
    row = conn.execute(
        "INSERT INTO project_milestones (project_id, name, target_date, owner, status) "
        "VALUES (%s, %s, %s, %s, %s) RETURNING id",
        (project_id, name, target_date, owner, status),
    ).fetchone()
    return str(row["id"])


def update_milestone_status(conn, project_id: str, milestone_id: str, new_status: str) -> dict:
    """The first UPDATE path into project_milestones.status this codebase has ever had (Phase 31) --
    previously only INSERT-at-creation or Intake's full delete+reinsert could set it. Fetches the
    CURRENT status BEFORE updating so the caller can detect a real not-done -> done transition, not
    just "status changed" -- this function has no opinion on notifications, single responsibility,
    mirrors create_task/create_milestone not knowing about notifications either."""
    row = conn.execute(
        "SELECT status, name FROM project_milestones WHERE id = %s AND project_id = %s",
        (milestone_id, project_id),
    ).fetchone()
    if row is None:
        return {"updated": False, "error": "milestone not found for this project"}

    old_status = row["status"]
    conn.execute(
        "UPDATE project_milestones SET status = %s WHERE id = %s", (new_status, milestone_id)
    )
    return {"updated": True, "old_status": old_status, "new_status": new_status, "name": row["name"]}


def create_dependency(conn, org_id: str, task_id: str, depends_on_task_id: str) -> dict:
    """Application-level checks, entirely pre-INSERT, so a bad request never touches the DB's own
    constraints (task_dependencies has no project_id column of its own, and the DB only enforces
    task_id != depends_on_task_id and (task_id, depends_on_task_id) uniqueness) -- fail-closed with
    a returned {"error": ...} like every other cross-entity write in this codebase, never a raised
    IntegrityError a caller has to know to catch.

    Scoped to ORG, not project (Phase 36) -- confirmed with the user: a task dependency may now
    legitimately cross two different projects in the same org (this is what makes cross-project
    dependency-chain detection in portfolio_agent.cross_project_dependencies possible), but never
    crosses an org boundary, which stays a hard tenancy guarantee."""
    if str(task_id) == str(depends_on_task_id):
        return {"created": False, "error": "A task cannot depend on itself."}

    rows = conn.execute(
        "SELECT t.id FROM tasks t JOIN projects p ON p.id = t.project_id "
        "WHERE t.id = ANY(%s) AND p.org_id = %s",
        ([task_id, depends_on_task_id], org_id),
    ).fetchall()
    found_ids = {str(r["id"]) for r in rows}
    if str(task_id) not in found_ids or str(depends_on_task_id) not in found_ids:
        return {"created": False, "error": "Both tasks must belong to your organization."}

    existing = conn.execute(
        "SELECT id FROM task_dependencies WHERE task_id = %s AND depends_on_task_id = %s",
        (task_id, depends_on_task_id),
    ).fetchone()
    if existing:
        return {"created": False, "error": "That dependency already exists."}

    row = conn.execute(
        "INSERT INTO task_dependencies (task_id, depends_on_task_id) VALUES (%s, %s) RETURNING id",
        (task_id, depends_on_task_id),
    ).fetchone()
    return {"created": True, "id": str(row["id"])}


def fetch_org_tasks_for_picker(conn, org_id: str) -> list[dict]:
    """Every task across every one of an org's projects, for the "Add dependency" form's task
    picker -- lets a user link to a task in a DIFFERENT project, not just the current one. Reused
    for the same-project picker too (one query serving both cases, filtered client-side/by the
    template as needed)."""
    rows = conn.execute(
        "SELECT t.id, t.title, t.project_id, p.project_name FROM tasks t "
        "JOIN projects p ON p.id = t.project_id WHERE p.org_id = %s ORDER BY p.project_name, t.title",
        (org_id,),
    ).fetchall()
    return [dict(row) for row in rows]
