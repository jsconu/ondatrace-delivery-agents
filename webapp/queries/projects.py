"""Everything keyed by one project: CRUD, groups, stakeholder-manager lookup, completion,
milestones, intake-session summaries, orchestration log, and open scope decisions."""

from __future__ import annotations

from pmo_agents.risk_agent.tools import fetch_tasks
from pmo_agents.status_agent.rubric import DEFAULT_THRESHOLDS


def fetch_project(conn, org_id: str, project_id: str) -> dict | None:
    """Ownership-checked single-project lookup for the project detail page's 404 gate -- no
    existing function checks org_id+id together (get_active_projects filters by org_id+status
    only; nothing else takes both org_id and project_id for a single lookup)."""
    row = conn.execute(
        "SELECT id, org_id, project_name, sponsor, problem_statement, intake_confidence, "
        "status, closed_at, operating_mode, budget_amount, target_completion_date, "
        "comms_cadence_days, comms_default_audience "
        "FROM projects WHERE id = %s AND org_id = %s",
        (project_id, org_id),
    ).fetchone()
    if row is None:
        return None
    project = dict(row)
    # Matches budget.tools.fetch_budget_amounts_batch's own float cast -- psycopg returns a
    # numeric column as decimal.Decimal, which can't be divided against a plain float elsewhere
    # (e.g. the project detail page's % used calculation).
    if project["budget_amount"] is not None:
        project["budget_amount"] = float(project["budget_amount"])
    return project


def fetch_project_managers_batch(conn, project_ids: list[str]) -> dict[str, list[str]]:
    """Use current project-manager assignments, falling back to named intake stakeholders."""
    if not project_ids:
        return {}
    result: dict[str, list[str]] = {str(pid): [] for pid in project_ids}
    for row in conn.execute(
        "SELECT pm.project_id, u.email FROM project_members pm JOIN users u ON u.id = pm.user_id "
        "JOIN projects p ON p.id = pm.project_id "
        "JOIN user_orgs uo ON uo.user_id = pm.user_id AND uo.org_id = p.org_id "
        "WHERE pm.project_id = ANY(%s::uuid[]) AND pm.role = 'manager' ORDER BY lower(u.email)",
        (project_ids,),
    ).fetchall():
        result[str(row["project_id"])].append(row["email"])
    assigned = {pid for pid, names in result.items() if names}
    rows = conn.execute(
        "SELECT project_id, name FROM project_stakeholders "
        "WHERE project_id = ANY(%s) AND role ILIKE %s",
        (project_ids, "%project manager%"),
    ).fetchall()
    for row in rows:
        pid = str(row["project_id"])
        # Collect fallback names separately so several stakeholders are preserved.
        if pid not in assigned:
            result[pid].append(row["name"])
    return result


def fetch_project_groups(conn, org_id: str) -> list[dict]:
    """Every group defined for this org, alphabetical -- the filter-pill list and the "add to
    group" picker on the Projects page both read from this. Purely a lightweight organizing/
    filtering layer over projects that already belong to this org -- never a second tenant
    boundary (Organizations stay that)."""
    rows = conn.execute(
        "SELECT id, name FROM project_groups WHERE org_id = %s ORDER BY lower(name)", (org_id,)
    ).fetchall()
    # id cast to str() -- psycopg returns a raw uuid.UUID otherwise, which would never compare
    # equal to the str ids fetch_project_groups_batch returns (confirmed live: the "already in
    # this group" exclusion silently never matched, so every group kept showing in "add to group"
    # even for a project already in it).
    return [{"id": str(r["id"]), "name": r["name"]} for r in rows]


def fetch_project_groups_batch(conn, project_ids: list[str]) -> dict[str, list[dict]]:
    """Groups per project, batched -- mirrors fetch_project_managers_batch's own shape. A project
    can belong to several groups at once (many-to-many), so each entry is a list, alphabetical."""
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT m.project_id, g.id, g.name FROM project_group_memberships m "
        "JOIN project_groups g ON g.id = m.group_id "
        "WHERE m.project_id = ANY(%s) ORDER BY lower(g.name)",
        (project_ids,),
    ).fetchall()
    result: dict[str, list[dict]] = {pid: [] for pid in project_ids}
    for row in rows:
        result[str(row["project_id"])].append({"id": str(row["id"]), "name": row["name"]})
    return result


def create_project_group(conn, org_id: str, name: str) -> dict:
    """{"created": True, "group_id": str} on success, {"created": False, "error": str} on a
    duplicate name (project_groups_org_name_uidx is case-insensitive per org) or a blank name --
    never raises, matching this app's own "return an error dict, don't rely on the DB constraint
    to surface a clean message" convention (schedule.tools.create_dependency, etc.)."""
    name = name.strip()
    if not name:
        return {"created": False, "error": "Group name can't be blank."}
    existing = conn.execute(
        "SELECT 1 FROM project_groups WHERE org_id = %s AND lower(name) = lower(%s)", (org_id, name)
    ).fetchone()
    if existing is not None:
        return {"created": False, "error": f'A group named "{name}" already exists.'}
    row = conn.execute(
        "INSERT INTO project_groups (org_id, name) VALUES (%s, %s) RETURNING id", (org_id, name)
    ).fetchone()
    return {"created": True, "group_id": str(row["id"])}


def delete_project_group(conn, org_id: str, group_id: str) -> bool:
    """Ownership-checked -- only deletes a group that actually belongs to this org. Memberships
    cascade (project_group_memberships.group_id ON DELETE CASCADE) -- deleting a group never
    deletes the projects in it, just ungroups them."""
    result = conn.execute("DELETE FROM project_groups WHERE id = %s AND org_id = %s", (group_id, org_id))
    return result.rowcount > 0


def add_project_to_group(conn, org_id: str, project_id: str, group_id: str) -> dict:
    """Fail-closed: verifies both the project and the group actually belong to this org before
    writing the membership row, the same cross-entity ownership check schedule.tools.
    create_dependency already uses for a different pair of entities. ON CONFLICT DO NOTHING --
    adding a project to a group it's already in is a harmless no-op, not an error."""
    row = conn.execute(
        "SELECT (SELECT 1 FROM projects WHERE id = %s AND org_id = %s) AS project_ok, "
        "(SELECT 1 FROM project_groups WHERE id = %s AND org_id = %s) AS group_ok",
        (project_id, org_id, group_id, org_id),
    ).fetchone()
    if not row["project_ok"] or not row["group_ok"]:
        return {"added": False, "error": "That project or group could not be found in this org."}
    conn.execute(
        "INSERT INTO project_group_memberships (project_id, group_id) VALUES (%s, %s) "
        "ON CONFLICT DO NOTHING",
        (project_id, group_id),
    )
    return {"added": True}


def remove_project_from_group(conn, org_id: str, project_id: str, group_id: str) -> None:
    """No ownership check needed beyond the join itself -- a membership row referencing a group
    outside this org simply won't match and the DELETE is a harmless no-op."""
    conn.execute(
        "DELETE FROM project_group_memberships WHERE project_id = %s AND group_id = %s "
        "AND group_id IN (SELECT id FROM project_groups WHERE org_id = %s)",
        (project_id, group_id, org_id),
    )


def compute_project_completion(conn, project_id: str) -> dict:
    """Percent of this project's own tasks that are done -- reuses status_agent.rubric's own
    task_done_statuses definition (the same "is this task finished" test every other agent
    already uses) rather than inventing a second, competing one. percent_complete is None (not a
    false 0%) when the project has no tasks yet."""
    tasks = fetch_tasks(conn, project_id)
    done_statuses = DEFAULT_THRESHOLDS["task_done_statuses"]
    total = len(tasks)
    done = sum(1 for t in tasks if t.get("status") in done_statuses)
    return {
        "done_tasks": done, "total_tasks": total,
        "percent_complete": round(100 * done / total) if total else None,
    }


def fetch_intake_session_summary(conn, project_id: str) -> dict | None:
    """Read-only summary for the webapp's conversation view -- intake_sessions itself is written
    exclusively by src/pmo_agents/intake/session.py's load_or_create/persist; this is the first
    read of it from outside that module."""
    row = conn.execute(
        "SELECT status, transcript, open_questions, extracted_state, quick_replies "
        "FROM intake_sessions WHERE project_id = %s",
        (project_id,),
    ).fetchone()
    return dict(row) if row else None


def fetch_orchestration_log(conn, org_id: str, limit: int = 200) -> list[dict]:
    """No function anywhere in src/ reads orchestration_log back (only test files query it) --
    Orchestrator has had zero web presence until now. Not paginated -- data volumes are still
    small at this product's current stage; a hard limit avoids unbounded rendering rather than
    building real pagination for a first pass."""
    rows = conn.execute(
        "SELECT * FROM orchestration_log WHERE org_id = %s ORDER BY created_at DESC LIMIT %s",
        (org_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_open_scope_decisions(conn, project_id: str) -> list[dict]:
    """No existing read function anywhere touches scope_decisions_queue -- backlog_ba/tools.py
    only ever INSERTs into it. This is the first read, and lives here (not backlog_ba/tools.py)
    since Backlog/BA's own agent code never needs to list open decisions, only the webapp does."""
    rows = conn.execute(
        "SELECT sd.*, bi.title AS backlog_item_title FROM scope_decisions_queue sd "
        "LEFT JOIN backlog_items bi ON bi.id = sd.backlog_item_id "
        "WHERE sd.project_id = %s AND sd.status = 'open' ORDER BY sd.created_at DESC",
        (project_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def fetch_milestones_batch(conn, project_ids: list[str]) -> dict:
    """Mirrors portfolio_agent.tools.fetch_tasks_batch's exact shape -- only the portfolio schedule
    view (Phase 28) needs a batched multi-project milestone fetch; no agent has a use case for it."""
    if not project_ids:
        return {}
    rows = conn.execute(
        "SELECT * FROM project_milestones WHERE project_id = ANY(%s)", (project_ids,)
    ).fetchall()
    batch: dict = {pid: [] for pid in project_ids}
    for row in rows:
        batch.setdefault(str(row["project_id"]), []).append(dict(row))
    return batch

