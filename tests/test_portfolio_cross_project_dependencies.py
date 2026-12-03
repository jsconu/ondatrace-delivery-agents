from datetime import date, timedelta

from pmo_agents.portfolio_agent.cross_project_dependencies import (
    cross_project_dependency_as_risk_group,
    detect_cross_project_dependency_conflicts,
)

NOW = date(2026, 3, 1)
PROJECT_NAMES = {"proj-a": "Project A", "proj-b": "Project B"}


def _task(task_id, project_id, title, due_date=None, status="in_progress"):
    return {
        "id": task_id, "project_id": project_id, "title": title, "owner": None,
        "status": status, "due_date": due_date, "planned_start_date": None,
    }


def test_dependency_across_two_projects_is_flagged():
    root = _task("t1", "proj-a", "Root task", due_date=NOW - timedelta(days=20))
    downstream = _task("t2", "proj-b", "Downstream task")
    tasks = [root, downstream]
    dependencies = [{"task_id": "t2", "depends_on_task_id": "t1"}]

    conflicts = detect_cross_project_dependency_conflicts(tasks, dependencies, PROJECT_NAMES, NOW)

    assert len(conflicts) == 1
    assert conflicts[0]["distinct_project_count"] == 2
    project_ids = {p["project_id"] for p in conflicts[0]["projects"]}
    assert project_ids == {"proj-a", "proj-b"}


def test_same_project_chain_not_flagged_here():
    root = _task("t1", "proj-a", "Root task", due_date=NOW - timedelta(days=20))
    downstream = _task("t2", "proj-a", "Downstream task")
    tasks = [root, downstream]
    dependencies = [{"task_id": "t2", "depends_on_task_id": "t1"}]

    conflicts = detect_cross_project_dependency_conflicts(tasks, dependencies, PROJECT_NAMES, NOW)

    assert conflicts == []


def test_no_overdue_root_means_no_conflict():
    root = _task("t1", "proj-a", "Root task", due_date=NOW + timedelta(days=20))  # not overdue
    downstream = _task("t2", "proj-b", "Downstream task")
    tasks = [root, downstream]
    dependencies = [{"task_id": "t2", "depends_on_task_id": "t1"}]

    conflicts = detect_cross_project_dependency_conflicts(tasks, dependencies, PROJECT_NAMES, NOW)

    assert conflicts == []


def test_as_risk_group_shape():
    root = _task("t1", "proj-a", "Root task", due_date=NOW - timedelta(days=20))
    downstream = _task("t2", "proj-b", "Downstream task")
    tasks = [root, downstream]
    dependencies = [{"task_id": "t2", "depends_on_task_id": "t1"}]

    conflict = detect_cross_project_dependency_conflicts(tasks, dependencies, PROJECT_NAMES, NOW)[0]
    group = cross_project_dependency_as_risk_group(conflict)

    assert group["source"] == "cross_project_dependency"
    assert group["project_count"] == 2
    assert group["category"] == "dependency"
    assert "Root task" in group["theme"]
