"""Deterministic shared-resource conflict detection -- pure, no DB/LLM. Grouping key is the task
OWNER, not per-project or per-task -- this is what makes "one entry, not three" true by
construction, the same collapsing trick Risk Agent's dependency-chain "roots" logic uses.
"""

from __future__ import annotations

from datetime import date, datetime

DEFAULT_THRESHOLDS = {
    "min_distinct_projects_for_conflict": 3,
    "task_done_statuses": ["done", "cancelled"],
    "blocked_statuses": ["blocked"],
}


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    return value


def _is_troubled(task: dict, now_date, cfg: dict) -> bool:
    if task.get("status") in cfg["blocked_statuses"]:
        return True
    due_date = task.get("due_date")
    return bool(due_date and due_date < now_date and task.get("status") not in cfg["task_done_statuses"])


def detect_shared_resource_conflicts(
    tasks_batch: dict[str, list[dict]], project_names: dict[str, str], now, config: dict | None = None
) -> list[dict]:
    """"Conflict" = one non-null task owner with >= 1 troubled task (blocked, or overdue-and-not-
    done) in each of >= min_distinct_projects_for_conflict DISTINCT projects."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    now_date = _as_date(now)

    troubled_by_owner: dict[str, dict[str, list[str]]] = {}
    for project_id, tasks in tasks_batch.items():
        for t in tasks:
            owner = t.get("owner")
            if not owner or not _is_troubled(t, now_date, cfg):
                continue
            troubled_by_owner.setdefault(owner, {}).setdefault(project_id, []).append(str(t["id"]))

    conflicts = []
    for owner, projects in troubled_by_owner.items():
        if len(projects) < cfg["min_distinct_projects_for_conflict"]:
            continue
        conflicts.append(
            {
                "conflict_key": f"resource_conflict:{owner}",
                "owner": owner,
                "projects": [
                    {
                        "project_id": pid,
                        "project_name": project_names.get(pid, pid),
                        "troubled_task_ids": task_ids,
                        "troubled_task_count": len(task_ids),
                    }
                    for pid, task_ids in projects.items()
                ],
                "distinct_project_count": len(projects),
                "severity": "high" if len(projects) >= cfg["min_distinct_projects_for_conflict"] + 2 else "medium",
            }
        )
    return conflicts


def resource_conflict_as_risk_group(conflict: dict) -> dict:
    """Converts a conflict into a synthetic risk-group-shaped entry for
    top_risks_across_portfolio -- never written back to risk_register, which stays Risk Agent's
    table exclusively."""
    return {
        "group_key": conflict["conflict_key"],
        "severity": conflict["severity"],
        "category": "resource",
        "projects": conflict["projects"],
        "project_count": conflict["distinct_project_count"],
        "theme": (
            f"'{conflict['owner']}' has blocked/overdue tasks across "
            f"{conflict['distinct_project_count']} projects"
        ),
        "source": "resource_conflict",
    }
