"""The layered schedule: phase > deliverable > task, from tasks.parent_task_id (migration 066).
Pure, no DB.

Three levels at most. A chain deeper than that (possible from an import) is shown with everything
below level 3 at level 3, rather than dropped. A task whose parent is missing, or that sits in a
cycle, is treated as a top-level line -- a broken link never hides work.

Parent lines roll up from their children: the earliest start, the latest finish, and the most
urgent status. A parent's own dates, when a source gave it some, are kept alongside and flagged if
they disagree with the rollup.
"""

from __future__ import annotations

from datetime import date

MAX_DEPTH = 3
DETAIL_LEVELS = {"high": 1, "more": 2, "all": 3}
DEFAULT_DETAIL = "high"

# Most urgent first; a parent takes the most urgent status among its children.
_STATUS_ORDER = ["blocked", "late", "in_progress", "not_started", "done", "cancelled"]
_DONE = {"done"}
_CANCELLED = {"cancelled"}
_NOT_STARTED = {"not_started", "backlog", "todo"}
_BLOCKED = {"blocked"}
# Work that no longer needs anyone: left out of "next 14 days" and hidden-critical-work lists.
CLOSED_STATUSES = ("done", "cancelled")


def task_state(task: dict, today: date) -> str:
    """One of blocked / late / in_progress / not_started / done / cancelled for a single task. Work
    past its due date that isn't finished is late, whatever its tool says."""
    raw = task.get("status") or "not_started"
    if raw in _DONE:
        return "done"
    if raw in _CANCELLED:
        return "cancelled"
    if raw in _BLOCKED:
        return "blocked"
    due = task.get("due_date")
    if due and due < today:
        return "late"
    return "not_started" if raw in _NOT_STARTED else "in_progress"


def _worst(states: list[str]) -> str:
    live = [s for s in states if s != "cancelled"]
    if not live:
        return "cancelled"
    if all(s == "done" for s in live):
        return "done"
    if all(s in ("not_started",) for s in live):
        return "not_started"
    ranked = min(live, key=_STATUS_ORDER.index)
    # Mixed done/not-started work is under way even though no single task says in_progress.
    return "in_progress" if ranked in ("not_started", "done") else ranked


def build_tree(tasks: list[dict]) -> list[dict]:
    """tasks: dicts with id, parent_task_id, title, planned_start_date, due_date, status, owner.
    Returns root nodes {task, children, depth} in a stable order (start date, then title)."""
    by_id = {str(t["id"]): t for t in tasks}
    children: dict[str | None, list[dict]] = {}
    for t in tasks:
        parent = str(t["parent_task_id"]) if t.get("parent_task_id") else None
        if parent not in by_id:
            parent = None
        children.setdefault(parent, []).append(t)

    placed: set[str] = set()

    def make(t, depth):
        tid = str(t["id"])
        placed.add(tid)
        kids = [make(c, depth + 1) for c in children.get(tid, []) if str(c["id"]) not in placed]
        node = {"task": t, "depth": min(depth, MAX_DEPTH - 1), "children": _ordered(kids)}
        own = [d for d in (t.get("planned_start_date"), t.get("due_date")) if d]
        node["_first"] = min(own + [k["_first"] for k in kids if k["_first"]], default=None)
        return node

    roots = [make(t, 0) for t in children.get(None, [])]
    # Tasks only reachable through a cycle never hang off a root; show them at the top.
    for t in tasks:
        if str(t["id"]) not in placed:
            roots.append(make(t, 0))
    return _ordered(roots)


def _ordered(nodes: list[dict]) -> list[dict]:
    """Siblings in date order -- by the earliest date anywhere under each, so a phase with no dates of
    its own sits where its work starts -- then by title; undated lines last."""
    return sorted(nodes, key=lambda n: (n["_first"] or date.max, (n["task"].get("title") or "").lower()))


def rollup(node: dict, today: date) -> dict:
    """{start, end, state, own_start, own_end, disagrees, task_count} for a node and everything
    under it."""
    t = node["task"]
    own_start, own_end = t.get("planned_start_date"), t.get("due_date")
    if not node["children"]:
        start = own_start or own_end
        end = own_end or own_start
        return {"start": start, "end": end, "state": task_state(t, today), "own_start": own_start,
                "own_end": own_end, "disagrees": False, "task_count": 1}
    parts = [rollup(c, today) for c in node["children"]]
    starts = [p["start"] for p in parts if p["start"]]
    ends = [p["end"] for p in parts if p["end"]]
    start, end = (min(starts) if starts else own_start), (max(ends) if ends else own_end)
    disagrees = bool(own_end and ends and own_end != max(ends)) or bool(own_start and starts and own_start != min(starts))
    return {"start": start, "end": end, "state": _worst([p["state"] for p in parts]), "own_start": own_start,
            "own_end": own_end, "disagrees": disagrees, "task_count": sum(p["task_count"] for p in parts)}


def visible_rows(roots: list[dict], detail: str, opened: set[str] | None = None,
                 closed: set[str] | None = None, today: date | None = None) -> list[dict]:
    """The rows a detail level shows, top to bottom: High level shows level 1, More details levels
    1-2, Most detailed everything. `opened` / `closed` hold task ids a person expanded or collapsed
    by hand, on top of the level. Each row: {task, depth, has_children, open, rollup}."""
    today = today or date.today()
    shown_depth = DETAIL_LEVELS.get(detail, DETAIL_LEVELS[DEFAULT_DETAIL])
    if shown_depth >= MAX_DEPTH:
        # Most detailed opens everything, including lines below the third level (shown at the third).
        shown_depth = float("inf")
    opened, closed = opened or set(), closed or set()
    rows: list[dict] = []

    def walk(nodes):
        for n in nodes:
            tid = str(n["task"]["id"])
            has_children = bool(n["children"])
            is_open = has_children and tid not in closed and (n["depth"] + 1 < shown_depth or tid in opened)
            rows.append({"task": n["task"], "depth": n["depth"], "has_children": has_children,
                         "open": is_open, "rollup": rollup(n, today)})
            if is_open:
                walk(n["children"])

    walk(roots)
    return rows


def depth_of(tasks_by_id: dict[str, dict], task_id: str) -> int:
    """How many levels sit above a task (0 for a top-level line), following parent links and
    stopping at a cycle."""
    depth, seen, cur = 0, {task_id}, tasks_by_id.get(task_id)
    while cur and cur.get("parent_task_id"):
        pid = str(cur["parent_task_id"])
        if pid in seen or pid not in tasks_by_id:
            break
        seen.add(pid)
        depth += 1
        cur = tasks_by_id[pid]
    return depth


def subtree_height(tasks: list[dict], task_id: str) -> int:
    """Levels at and below a task (1 for a task with no children)."""
    kids: dict[str, list[str]] = {}
    for t in tasks:
        if t.get("parent_task_id"):
            kids.setdefault(str(t["parent_task_id"]), []).append(str(t["id"]))

    def height(tid, seen):
        below = [height(c, seen | {c}) for c in kids.get(tid, []) if c not in seen]
        return 1 + max(below, default=0)

    return height(task_id, {task_id})


def can_set_parent(tasks: list[dict], task_id: str, parent_id: str | None) -> str | None:
    """None when task_id may move under parent_id; otherwise why not, in plain words. Keeps the
    schedule to three levels and free of cycles."""
    if not parent_id:
        return None
    by_id = {str(t["id"]): t for t in tasks}
    if parent_id not in by_id or task_id not in by_id:
        return "Both lines must be in this project."
    if parent_id == task_id:
        return "A line can't sit under itself."
    cur, seen = by_id[parent_id], set()
    while cur and cur.get("parent_task_id"):
        pid = str(cur["parent_task_id"])
        if pid == task_id:
            return "That would put a line under one of its own sub-lines."
        if pid in seen:
            break
        seen.add(pid)
        cur = by_id.get(pid)
    if depth_of(by_id, parent_id) + 1 + subtree_height(tasks, task_id) > MAX_DEPTH:
        return "The schedule goes three levels deep at most: phase, deliverable, task."
    return None
