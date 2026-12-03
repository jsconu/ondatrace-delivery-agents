"""Which milestone(s) a task sits upstream of, via the same dependency-graph traversal Risk
Agent's own dependency-chain detector already uses for overdue-chain detection (reused shape, not
reimplemented) -- a qualitative flag ("this task is upstream of Milestone X"), not a recalculated
date. Real date propagation through dependencies is separate, larger, not-yet-built work
(BACKLOG.md item 10 -- dependency-linked scheduling robust enough for EVM).

Pure, no database access -- the caller (task_update_agent/tools.py, and later the Meeting Agent)
fetches tasks/dependencies/milestone-links and passes them in.
"""

from __future__ import annotations

from collections import deque


def compute_upstream_milestones(task_id: str, tasks: list[dict], dependencies: list[dict]) -> list[dict]:
    """tasks: each a dict with at least {"id", "linked_milestone_id", "linked_milestone_name"} --
    the shape task_update_agent.tools.fetch_tasks_with_milestone_links returns. dependencies:
    {"task_id", "depends_on_task_id"} rows (risk_agent.tools.fetch_dependencies's own shape,
    reused directly, not re-fetched here).

    Walks FORWARD from task_id through its dependents (tasks that depend on it, i.e. successors --
    the same "dependents" map Risk Agent's detect_dependency_chain_risks already builds), including
    task_id's own direct milestone link if it has one. Returns [{"milestone_id",
    "milestone_name"}, ...], deduplicated, in the order first reached (task_id's own link first,
    then breadth-first through its successors)."""
    tasks_by_id = {str(t["id"]): t for t in tasks}

    dependents: dict[str, list[str]] = {}
    for d in dependencies:
        dependents.setdefault(str(d["depends_on_task_id"]), []).append(str(d["task_id"]))

    task_id = str(task_id)
    visited = {task_id}
    queue = deque([task_id])
    reachable = []
    while queue:
        current = queue.popleft()
        reachable.append(current)
        for successor in dependents.get(current, []):
            if successor not in visited:
                visited.add(successor)
                queue.append(successor)

    seen_milestones: set[str] = set()
    impacted: list[dict] = []
    for tid in reachable:
        task = tasks_by_id.get(tid)
        if task is None:
            continue
        milestone_id = task.get("linked_milestone_id")
        if milestone_id and str(milestone_id) not in seen_milestones:
            seen_milestones.add(str(milestone_id))
            impacted.append({"milestone_id": str(milestone_id), "milestone_name": task.get("linked_milestone_name")})
    return impacted
