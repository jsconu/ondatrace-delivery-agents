"""Cross-project dependency-chain detection (Phase 36) -- reuses risk_agent.rubric's own
detect_dependency_chain_risks directly by import (confirmed project-agnostic internally: it only
ever reads task_id/depends_on_task_id/due_date/status, never project_id), fed org-wide task/
dependency data instead of one project's. Filters the result down to chains whose task set spans
MORE THAN ONE project_id -- a same-project chain is already Risk Agent's own per-project job; this
only surfaces the genuinely new cross-project case.
"""

from __future__ import annotations

from pmo_agents.risk_agent.rubric import detect_dependency_chain_risks


def fetch_org_tasks_and_dependencies(conn, project_ids: list[str]) -> tuple[list[dict], list[dict]]:
    """Batched org-wide read: every task across the given projects, WITH project_id on each row
    (unlike risk_agent.tools.fetch_tasks's own per-project omission -- that function never needs
    it, this one does), plus every dependency edge touching any of those tasks on either side
    (unlike risk_agent.tools.fetch_dependencies, which only matches on the task_id side of a
    single project)."""
    if not project_ids:
        return [], []
    task_rows = conn.execute(
        "SELECT id, project_id, title, owner, status, due_date, planned_start_date "
        "FROM tasks WHERE project_id = ANY(%s)",
        (project_ids,),
    ).fetchall()
    tasks = [dict(r) for r in task_rows]
    task_ids = [str(t["id"]) for t in tasks]
    if not task_ids:
        return tasks, []
    dep_rows = conn.execute(
        "SELECT task_id, depends_on_task_id FROM task_dependencies "
        "WHERE task_id = ANY(%s) OR depends_on_task_id = ANY(%s)",
        (task_ids, task_ids),
    ).fetchall()
    return tasks, [dict(r) for r in dep_rows]


def detect_cross_project_dependency_conflicts(
    tasks: list[dict], dependencies: list[dict], project_names: dict[str, str], now, config: dict | None = None,
) -> list[dict]:
    tasks_by_id = {str(t["id"]): t for t in tasks}
    risks = detect_dependency_chain_risks(tasks, dependencies, now, config)

    conflicts = []
    for risk_key, risk in risks.items():
        task_ids_in_chain = {e["task_id"] for e in risk["evidence"]}
        project_ids_in_chain = {
            str(tasks_by_id[tid]["project_id"]) for tid in task_ids_in_chain if tid in tasks_by_id
        }
        if len(project_ids_in_chain) <= 1:
            continue  # same-project chain -- Risk Agent's own job, not a new finding here
        conflicts.append(
            {
                "conflict_key": f"cross_project_dependency:{risk_key}",
                "severity": risk["severity"],
                "projects": [
                    {"project_id": pid, "project_name": project_names.get(pid, pid)}
                    for pid in sorted(project_ids_in_chain)
                ],
                "distinct_project_count": len(project_ids_in_chain),
                "risk_description": risk["risk_description"],
                "evidence": risk["evidence"],
            }
        )
    return conflicts


def cross_project_dependency_as_risk_group(conflict: dict) -> dict:
    """Mirrors resource_conflicts.py/capacity_conflicts.py's own conversion shape exactly."""
    return {
        "group_key": conflict["conflict_key"],
        "severity": conflict["severity"],
        "category": "dependency",
        "projects": conflict["projects"],
        "project_count": conflict["distinct_project_count"],
        "theme": f"Cross-project dependency: {conflict['risk_description']}",
        "source": "cross_project_dependency",
    }
