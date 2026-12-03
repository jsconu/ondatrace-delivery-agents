"""Who works on which project, and what Today leads with for each person.

A leader (an Owner, or someone with Portfolio access and no project of their own) sees portfolio
issues first. In a pilot organization each person says which they are (pilot_setup.work_role), and that
decides it instead. A project manager sees only their own projects' items. Someone with Portfolio access
who is also on projects can switch between the two; someone without Portfolio access sees only their
projects. A person with no Portfolio access and no project yet sees an empty queue until the Owner
assigns a project; missing assignments never grant portfolio visibility.
"""

from __future__ import annotations

ROLES = {"manager": "Manager", "member": "Member"}
FOCUS_OPTIONS = {"portfolio": "Portfolio", "my_projects": "My projects"}


def list_project_members(conn, project_id: str) -> list[dict]:
    rows = conn.execute(
        "SELECT pm.user_id, pm.role, u.email FROM project_members pm JOIN users u ON u.id = pm.user_id "
        "WHERE pm.project_id = %s ORDER BY pm.role, lower(u.email)",
        (project_id,),
    ).fetchall()
    return [{"user_id": str(r["user_id"]), "role": r["role"], "email": r["email"]} for r in rows]


def set_project_member(conn, org_id: str, project_id: str, user_id: str, role: str, added_by: str | None = None) -> None:
    """Adds a person to a project, or changes their role on it. Both must belong to org_id."""
    if role not in ROLES:
        raise ValueError("Choose Manager or Member.")
    ok = conn.execute(
        "SELECT 1 FROM projects p JOIN user_orgs uo ON uo.org_id = p.org_id "
        "WHERE p.id = %s AND p.org_id = %s AND uo.user_id = %s",
        (project_id, org_id, user_id),
    ).fetchone()
    if ok is None:
        raise ValueError("That person isn't a member of this organization.")
    conn.execute(
        "INSERT INTO project_members (project_id, user_id, role, added_by) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (project_id, user_id) DO UPDATE SET role = EXCLUDED.role",
        (project_id, user_id, role, added_by),
    )


def remove_project_member(conn, project_id: str, user_id: str) -> None:
    conn.execute("DELETE FROM project_members WHERE project_id = %s AND user_id = %s", (project_id, user_id))


def user_project_ids(conn, org_id: str, user_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT pm.project_id FROM project_members pm JOIN projects p ON p.id = pm.project_id "
        "WHERE pm.user_id = %s AND p.org_id = %s",
        (user_id, org_id),
    ).fetchall()
    return [str(r["project_id"]) for r in rows]


def resolve_today_scope(conn, org_id: str, user_id: str, *, is_owner: bool, can_access_portfolio: bool) -> dict:
    """What Today shows this person:
    focus: "portfolio" or "my_projects";
    project_ids: the projects Today is narrowed to, or None for the whole org;
    options: the focuses they may switch between (empty when there is no choice);
    restricted: True when they may only see their own projects' items anywhere on Today;
    role: "leader", "project_manager", "admin" (only manages the account), or None when they haven't said.
    Only leader and project manager change the default focus; anyone else defaults by Owner or not."""
    row = conn.execute(
        "SELECT today_focus, work_role FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user_id),
    ).fetchone()
    chosen = row["today_focus"] if row else None
    role = row["work_role"] if row else None
    mine = user_project_ids(conn, org_id, user_id)
    has_portfolio = bool(is_owner or can_access_portfolio)

    if not has_portfolio:
        return {"focus": "my_projects", "project_ids": mine, "options": [], "restricted": True,
                "my_project_ids": mine, "role": role}
    if not mine:
        return {"focus": "portfolio", "project_ids": None, "options": [], "restricted": False,
                "my_project_ids": [], "role": role}
    default = {"leader": "portfolio", "project_manager": "my_projects"}.get(role) or (
        "portfolio" if is_owner else "my_projects")
    focus = chosen if chosen in FOCUS_OPTIONS else default
    return {
        "focus": focus,
        "project_ids": mine if focus == "my_projects" else None,
        "options": list(FOCUS_OPTIONS),
        "restricted": False,
        "my_project_ids": mine,
        "role": role,
    }


def shows_per_source(scope: dict) -> bool:
    """Whether Today includes the per-source suggestions of the projects it's narrowed to. A project
    manager's own projects' suggestions earn a place on their Today even when they touch no other
    project; a leader's Today keeps to the portfolio pass's findings."""
    return scope["focus"] == "my_projects" and bool(scope["project_ids"])


def set_today_focus(conn, org_id: str, user_id: str, focus: str | None) -> None:
    if focus is not None and focus not in FOCUS_OPTIONS:
        raise ValueError("unknown Today focus")
    conn.execute(
        "UPDATE user_orgs SET today_focus = %s WHERE org_id = %s AND user_id = %s", (focus, org_id, user_id),
    )
