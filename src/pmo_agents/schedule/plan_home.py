"""Where a project's plan lives, and work that exists only in Ondatrace (migration 068).

Ondatrace never asks anyone to copy a task into the plan's own tool: two plans kept by hand drift
apart, which is the problem it exists to catch. When a person adds a line here while the plan lives
in Jira, Smartsheet or a plan file, they say what's true about it instead: it's only in Ondatrace,
it could affect the critical path, and who can't see it. Work that is all three (only here, critical,
not done) is the risk worth surfacing: is_hidden_critical, fetch_hidden_critical_work.

If the same task later arrives from the tool's sync or import, it merges into the line a person added
here (claim_ondatrace_task, adopt_task) so it never shows twice, and the "only here" flags clear.
"""

from __future__ import annotations

from pmo_agents.schedule.hierarchy import CLOSED_STATUSES
from pmo_agents.schedule.sources import source_name
from pmo_agents.schedule.source_refresh import lock_source_refresh, retain_approved_fields

ONDATRACE = "ondatrace"
FILE_IMPORT = "file_import"
# task_sources.source_key of a line a person added by hand; an accepted suggestion uses "accepted".
ADDED_BY_PERSON = "created"
_MERGED_FIELDS = ("owner", "status", "due_date", "planned_start_date")


def _connector_key(connector_id) -> str:
    return f"connector:{connector_id}"


def _options_for(conn, project_ids: list[str]) -> dict[str, list[dict]]:
    """project id -> what its plan can live in: Ondatrace, each planning tool connected to it, and
    its plan file when one has been imported. Two queries for any number of projects."""
    options = {pid: [{"key": ONDATRACE, "name": "Ondatrace"}] for pid in project_ids}
    for c in conn.execute(
        "SELECT id, project_id, connector_type, display_name FROM org_connectors "
        "WHERE project_id = ANY(%s::uuid[]) AND category = 'ppm' ORDER BY created_at",
        (project_ids,),
    ).fetchall():
        options[str(c["project_id"])].append(
            {"key": _connector_key(c["id"]), "name": c["display_name"] or source_name(c["connector_type"])},
        )
    for r in conn.execute(
        "SELECT project_id, source_label FROM project_imports WHERE project_id = ANY(%s::uuid[])", (project_ids,),
    ).fetchall():
        options[str(r["project_id"])].append({"key": FILE_IMPORT, "name": r["source_label"] or "Your plan file"})
    return options


def plan_home_options(conn, project_id: str) -> list[dict]:
    """[{"key", "name"}] for one project; see _options_for."""
    return _options_for(conn, [str(project_id)])[str(project_id)]


def resolve_plan_homes(conn, project_ids: list[str]) -> dict[str, dict]:
    """project id -> its plan home: its saved choice when still available, else its first connected
    planning tool, else its plan file, else Ondatrace. {"key", "name", "chosen"}"""
    project_ids = sorted({str(p) for p in project_ids})
    if not project_ids:
        return {}
    options = _options_for(conn, project_ids)
    saved = {
        str(r["id"]): r["plan_home"] for r in conn.execute(
            "SELECT id, plan_home FROM projects WHERE id = ANY(%s::uuid[])", (project_ids,),
        ).fetchall()
    }
    out = {}
    for pid in project_ids:
        by_key = {o["key"]: o for o in options[pid]}
        if saved.get(pid) in by_key:
            out[pid] = {**by_key[saved[pid]], "chosen": True}
            continue
        default = next((o for o in options[pid] if o["key"].startswith("connector:")), None) \
            or by_key.get(FILE_IMPORT) or by_key[ONDATRACE]
        out[pid] = {**default, "chosen": False}
    return out


def resolve_plan_home(conn, project_id: str) -> dict:
    return resolve_plan_homes(conn, [project_id])[str(project_id)]


def set_plan_home(conn, project_id: str, key: str) -> dict:
    if key not in {o["key"] for o in plan_home_options(conn, project_id)}:
        raise ValueError("That isn't connected to this project.")
    conn.execute("UPDATE projects SET plan_home = %s WHERE id = %s", (key, project_id))
    return resolve_plan_home(conn, project_id)


def set_task_flags(
    conn, org_id: str, project_id: str, task_id: str, *, only_in_ondatrace: bool, critical_path: bool,
    hidden_from_user_ids: list[str] | None = None, hidden_from_teams: list[str] | None = None,
) -> None:
    """Record what the person adding or reviewing a line says about it. People must belong to the
    org; team names are free text (Ondatrace has no teams yet), trimmed and de-duplicated."""
    users = [
        str(r["user_id"]) for r in conn.execute(
            "SELECT user_id FROM user_orgs WHERE org_id = %s AND user_id::text = ANY(%s)",
            (org_id, [u for u in (hidden_from_user_ids or []) if u]),
        ).fetchall()
    ]
    teams: list[str] = []
    for t in hidden_from_teams or []:
        t = " ".join(t.split())
        if t and t.lower() not in {x.lower() for x in teams}:
            teams.append(t[:80])
    conn.execute(
        "UPDATE tasks SET only_in_ondatrace = %s, critical_path = %s, hidden_from_user_ids = %s::uuid[], "
        "hidden_from_teams = %s WHERE id = %s AND project_id = %s",
        (only_in_ondatrace, critical_path, users, teams, task_id, project_id),
    )


def split_teams(value: str | None) -> list[str]:
    return [t for t in (value or "").split(",") if t.strip()]


def is_hidden_critical(task: dict) -> bool:
    """Only in Ondatrace, could affect the critical path, and not done: the team working from the
    plan's own tool can't see work that matters. The one rule every place that surfaces it uses."""
    return bool(task.get("only_in_ondatrace") and task.get("critical_path")) \
        and (task.get("status") or "") not in CLOSED_STATUSES


def _person_label(email: str) -> str:
    """A short name for a person in a "not visible to" list: the part of their address before the @."""
    return email.split("@", 1)[0]


def hidden_from_labels(conn, tasks: list[dict], home_names: dict[str, str | None]) -> dict[str, list[str]]:
    """task id -> who can't see it, in words: people working from the plan's tool (when the line is
    only in Ondatrace and the plan lives elsewhere), then named people and teams. home_names maps a
    project id to its plan home's name, or None when Ondatrace is the plan. One query for all tasks."""
    user_ids = sorted({str(u) for t in tasks for u in (t.get("hidden_from_user_ids") or [])})
    emails = {}
    if user_ids:
        emails = {
            str(r["id"]): r["email"] for r in conn.execute(
                "SELECT id, email FROM users WHERE id = ANY(%s::uuid[])", (user_ids,),
            ).fetchall()
        }
    out = {}
    for t in tasks:
        labels = []
        home_name = home_names.get(str(t.get("project_id")))
        if t.get("only_in_ondatrace") and home_name:
            labels.append(f"people working from {home_name}")
        labels += [_person_label(emails[str(u)]) for u in (t.get("hidden_from_user_ids") or []) if str(u) in emails]
        labels += list(t.get("hidden_from_teams") or [])
        if labels:
            out[str(t["id"])] = labels
    return out


def claim_ondatrace_task(conn, project_id: str, title: str | None) -> str | None:
    """A sync or import is about to add a task that isn't in Ondatrace yet. If exactly one line a
    person added here by hand (not an accepted suggestion, and not yet tied to any tool) has the same
    title, return it so the tool's task merges into it instead of showing twice. More than one match
    is left alone rather than guessed."""
    if not title or not title.strip():
        return None
    rows = conn.execute(
        "SELECT t.id FROM tasks t WHERE t.project_id = %s AND t.external_id IS NULL "
        "AND EXISTS (SELECT 1 FROM task_sources ts WHERE ts.task_id = t.id AND ts.source = 'ondatrace' "
        "            AND ts.source_key = %s) "
        "AND lower(btrim(t.title)) = lower(btrim(%s))",
        (project_id, ADDED_BY_PERSON, title),
    ).fetchall()
    return str(rows[0]["id"]) if len(rows) == 1 else None


def adopt_task(conn, task_id: str, tool_name: str, *, external_source: str, external_id: str | None, values: dict) -> None:
    """Merge a tool's task into the line added here by hand: source fields refresh except active
    approved fields (a missing value keeps the line's own), the "only here" flags clear since the tool's users can see
    it now, and each field the merge changed is logged in task_update_log, so the task's history
    (and "newly slipped" on Today) shows what happened. values: title, owner, status, due_date,
    planned_start_date."""
    project = conn.execute('SELECT project_id FROM tasks WHERE id = %s', (task_id,)).fetchone()
    if project is None:
        raise ValueError('The task no longer exists')
    org_id = lock_source_refresh(conn, str(project['project_id']))
    before = conn.execute('SELECT * FROM tasks WHERE id = %s FOR UPDATE', (task_id,)).fetchone()
    values = retain_approved_fields(conn, org_id, str(before['project_id']), before, values)
    conn.execute(
        "UPDATE tasks SET external_source = %s, external_id = %s, title = %s, "
        "owner = COALESCE(%s, owner), status = COALESCE(%s, status), "
        "due_date = COALESCE(%s, due_date), planned_start_date = COALESCE(%s, planned_start_date), "
        "only_in_ondatrace = false, hidden_from_user_ids = '{}', hidden_from_teams = '{}' WHERE id = %s",
        (
            external_source, external_id, values["title"], values.get("owner"), values.get("status"),
            values.get("due_date"), values.get("planned_start_date"), task_id,
        ),
    )
    for field in _MERGED_FIELDS:
        new, old = values.get(field), before[field]
        if new is not None and str(new) != str(old):
            conn.execute(
                "INSERT INTO task_update_log (project_id, task_id, field, previous_value, new_value, rationale, status) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'auto_applied')",
                (before["project_id"], task_id, field, None if old is None else str(old), str(new),
                 f"Merged with the same task from {tool_name}."),
            )


def fetch_hidden_critical_work(conn, project_ids: list[str] | None, org_id: str | None = None) -> list[dict]:
    """Open lines that are only in Ondatrace and could affect the critical path (is_hidden_critical):
    work the team in the plan's own tool can't see. Narrowed to project_ids, or the whole org when
    project_ids is None. A fixed number of queries however many projects and tasks."""
    if project_ids is not None and not project_ids:
        return []
    rows = conn.execute(
        """
        SELECT t.id, t.title, t.owner, t.due_date, t.project_id, p.project_name,
               t.only_in_ondatrace, t.hidden_from_user_ids, t.hidden_from_teams
        FROM tasks t JOIN projects p ON p.id = t.project_id
        WHERE t.only_in_ondatrace AND t.critical_path AND coalesce(t.status, '') <> ALL(%s)
          AND (%s::uuid[] IS NULL OR t.project_id = ANY(%s::uuid[]))
          AND (%s::uuid IS NULL OR p.org_id = %s::uuid)
        ORDER BY p.project_name, t.due_date NULLS LAST, lower(t.title)
        """,
        (list(CLOSED_STATUSES), project_ids, project_ids, org_id, org_id),
    ).fetchall()
    tasks = [dict(r) for r in rows]
    homes = resolve_plan_homes(conn, [str(t["project_id"]) for t in tasks])
    labels = hidden_from_labels(
        conn, tasks, {pid: (h["name"] if h["key"] != ONDATRACE else None) for pid, h in homes.items()},
    )
    return [
        {
            "id": str(t["id"]), "title": t["title"], "owner": t["owner"], "due_date": t["due_date"],
            "project_id": str(t["project_id"]), "project_name": t["project_name"],
            "hidden_from": labels.get(str(t["id"]), []),
        }
        for t in tasks
    ]


def group_by_project(items: list[dict]) -> list[dict]:
    groups: dict[str, dict] = {}
    for item in items:
        g = groups.setdefault(item["project_id"], {"id": item["project_id"], "name": item["project_name"], "items": []})
        g["items"].append(item)
    return list(groups.values())
