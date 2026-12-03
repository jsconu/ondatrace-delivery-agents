"""The layered schedule as a page shows it (phase > deliverable > task, sources on every line), shared
by the project page and the full schedule page so both show the same thing. The toggles and the
open/close arrows link back to whichever page is showing it (base_path), keeping the other query
parameters that page uses.
"""

from __future__ import annotations

from datetime import date
from urllib.parse import urlencode

from pmo_agents.risk_agent.tools import fetch_dependencies
from pmo_agents.schedule.hierarchy import DETAIL_LEVELS, build_tree, visible_rows
from pmo_agents.schedule.layout import compute_dependency_edges, compute_timeline_layout
from pmo_agents.schedule.plan_home import hidden_from_labels, is_hidden_critical, resolve_plan_home
from pmo_agents.schedule.sources import fetch_task_sources
from pmo_agents.schedule.tools import fetch_schedule_tasks
from pmo_agents.status_agent.tools import fetch_milestones

_NOT_STARTED_STATUSES = {"not_started", "backlog", "todo"}
_BLOCKED_STATUSES = {"blocked"}
_DONE_STATUSES = {"done"}
_CANCELLED_STATUSES = {"cancelled"}

DETAIL_OPTIONS = [("high", "High level"), ("more", "More details"), ("all", "Most detailed")]
VIEW_OPTIONS = [("gantt", "Gantt"), ("table", "Table")]
_STATE_LABELS = {
    "blocked": "Blocked", "late": "Late", "in_progress": "In progress", "not_started": "Not started",
    "done": "Done", "cancelled": "Cancelled",
}


def css_status(raw_status: str | None) -> str:
    """Buckets a task's free-vocabulary status column into one of the 5 gantt-bar-* CSS classes
    (matching status_agent.rubric.DEFAULT_THRESHOLDS's own not_started/blocked/done-status
    groupings) -- anything unrecognized (e.g. a connector-synced in-progress-like value) falls into
    the same conservative "in_progress" bucket that rubric already treats as active/unclassified."""
    if raw_status in _NOT_STARTED_STATUSES:
        return "not_started"
    if raw_status in _BLOCKED_STATUSES:
        return "blocked"
    if raw_status in _DONE_STATUSES:
        return "done"
    if raw_status in _CANCELLED_STATUSES:
        return "cancelled"
    return "in_progress"


def id_set(value: str | None) -> set[str]:
    return {v for v in (value or "").split(",") if v}


def schedule_url(base_path: str, detail: str, view: str, opened: set[str], closed: set[str], anchor: str = "") -> str:
    params = {"detail": detail}
    if view != "gantt":
        params["view"] = view
    if opened:
        params["open"] = ",".join(sorted(opened))
    if closed:
        params["closed"] = ",".join(sorted(closed))
    return f"{base_path}?{urlencode(params)}{anchor}"


def _schedule_lines(rows, sources, dependencies, titles, url, hidden_from) -> list[dict]:
    """One entry per visible schedule line, with its sources and the link that opens or closes it.
    url(opened, closed) builds the link for a changed open/closed set."""
    waits_on: dict[str, list[str]] = {}
    for dep in dependencies:
        waits_on.setdefault(str(dep["task_id"]), []).append(titles.get(str(dep["depends_on_task_id"]), "another task"))
    lines = []
    for row in rows:
        t, r = row["task"], row["rollup"]
        tid = str(t["id"])
        toggle_url = None
        if row["has_children"]:
            toggle_url = url(tid, row["open"])
        lines.append({
            "id": tid, "title": t.get("title") or "(untitled task)", "depth": row["depth"],
            "has_children": row["has_children"], "open": row["open"], "toggle_url": toggle_url,
            "owner": t.get("owner"), "start": r["start"], "end": r["end"], "state": r["state"],
            "raw_status": t.get("status") or "not_started", "own_start": r["own_start"],
            "state_label": _STATE_LABELS[r["state"]], "disagrees": r["disagrees"], "own_end": r["own_end"],
            "task_count": r["task_count"], "waits_on": waits_on.get(tid, []),
            # "Only in Ondatrace" already says where it came from, so "Added in Ondatrace" is dropped.
            "sources": [
                s for s in sources.get(tid, []) if not (t.get("only_in_ondatrace") and s["source"] == "ondatrace")
            ],
            "only_here": bool(t.get("only_in_ondatrace")), "critical": bool(t.get("critical_path")),
            "missing_from_source": t.get("missing_from_source_at"),
            "hidden_from": hidden_from.get(tid, []),
            "hidden_from_user_ids": [str(u) for u in (t.get("hidden_from_user_ids") or [])],
            "hidden_from_teams": list(t.get("hidden_from_teams") or []),
        })
    return lines


def _layered_gantt_rows(rows: list[dict], milestones: list[dict]) -> list[dict]:
    """compute_timeline_layout rows for the visible schedule lines: a parent line's bar spans its
    rolled-up dates; a task's bar keeps its own status colour, as before."""
    out = []
    for row in rows:
        t, r = row["task"], row["rollup"]
        raw_status = t.get("status") or "not_started"
        out.append({
            "label": (" " * row["depth"]) + (t.get("title") or "(untitled task)"),
            "row_data": {"id": str(t["id"]), "kind": "group" if row["has_children"] else "task", "depth": row["depth"]},
            "bars": [{
                "start": r["start"], "end": r["end"], "status": raw_status,
                "css_status": "group" if row["has_children"] else css_status(raw_status),
            }],
            "markers": [],
        })
    for m in milestones:
        out.append({
            "label": m["name"] or "(untitled milestone)",
            "row_data": {"id": str(m["id"]), "kind": "milestone", "depth": 0},
            "bars": [],
            "markers": [{"date": m.get("target_date"), "status": m.get("status") or "planned"}],
        })
    return out


def build_schedule_view(
    conn, org_id: str, project_id: str, viewer_user_id: str, *, base_path: str, detail: str = "high",
    view: str = "gantt", opened: str | None = None, closed: str | None = None, anchor: str = "",
) -> dict:
    """Everything the layered schedule needs to render for one viewer: the visible lines with their
    sources, the Gantt layout, and the toggle links. Unknown detail/view values fall back to High level
    and Gantt."""
    detail = detail if detail in DETAIL_LEVELS else "high"
    view = view if view in dict(VIEW_OPTIONS) else "gantt"
    opened_ids, closed_ids = id_set(opened), id_set(closed)

    schedule_tasks = fetch_schedule_tasks(conn, project_id)
    dependencies = fetch_dependencies(conn, project_id)
    milestones = fetch_milestones(conn, project_id)
    rows = visible_rows(build_tree(schedule_tasks), detail, opened_ids, closed_ids, today=date.today())
    sources = fetch_task_sources(conn, org_id, [str(r["task"]["id"]) for r in rows], viewer_user_id)
    titles = {str(t["id"]): t.get("title") or "(untitled task)" for t in schedule_tasks}

    def toggle(task_id, is_open):
        o, c = set(opened_ids), set(closed_ids)
        if is_open:
            o.discard(task_id)
            c.add(task_id)
        else:
            c.discard(task_id)
            o.add(task_id)
        return schedule_url(base_path, detail, view, o, c, anchor)

    home = resolve_plan_home(conn, project_id)
    hidden_from = hidden_from_labels(
        conn, schedule_tasks, {str(project_id): home["name"] if home["key"] != "ondatrace" else None},
    )
    layout = compute_timeline_layout(_layered_gantt_rows(rows, milestones))
    parents = {str(t["parent_task_id"]) for t in schedule_tasks if t.get("parent_task_id")}
    return {
        "lines": _schedule_lines(rows, sources, dependencies, titles, toggle, hidden_from),
        "plan_home": home,
        # Open work only here that could affect the critical path: the team in the plan's own tool
        # can't see it (plan_home.is_hidden_critical). Each links to its line.
        "hidden_critical": sorted(
            ({"id": str(t["id"]), "title": titles[str(t["id"])]} for t in schedule_tasks if is_hidden_critical(t)),
            key=lambda x: x["title"].lower(),
        ),
        "layout": layout,
        "dependency_edges": compute_dependency_edges(dependencies, layout["positioned_rows"]),
        "milestones": milestones,
        "detail": detail, "view": view,
        "detail_links": [(k, label, schedule_url(base_path, k, view, set(), set(), anchor)) for k, label in DETAIL_OPTIONS],
        "view_links": [(k, label, schedule_url(base_path, detail, k, opened_ids, closed_ids, anchor)) for k, label in VIEW_OPTIONS],
        "has_hierarchy": any(t.get("parent_task_id") for t in schedule_tasks),
        # Work with no dates at all, whatever the level shown: tasks without sub-lines (a phase takes
        # its dates from its work) and milestones without a target date.
        "unscheduled": sorted(
            [titles[str(t["id"])] for t in schedule_tasks
             if not t.get("planned_start_date") and not t.get("due_date") and str(t["id"]) not in parents]
            + [m["name"] or "(untitled milestone)" for m in milestones if not m.get("target_date")],
            key=str.lower,
        ),
        "line_count": len(schedule_tasks),
        "parent_options": sorted(({"id": k, "title": v} for k, v in titles.items()), key=lambda x: x["title"].lower()),
    }
