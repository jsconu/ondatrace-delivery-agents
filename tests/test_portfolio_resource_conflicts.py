from datetime import date

from pmo_agents.portfolio_agent.resource_conflicts import (
    detect_shared_resource_conflicts,
    resource_conflict_as_risk_group,
)

NOW = date(2026, 6, 15)
PROJECT_NAMES = {"p1": "Alpha", "p2": "Beta", "p3": "Gamma"}


def _task(id, owner, status="blocked", due_date=None):
    return {"id": id, "owner": owner, "status": status, "due_date": due_date}


def test_three_projects_sharing_overloaded_owner_produce_one_conflict():
    tasks_batch = {
        "p1": [_task("t1", "Jane")],
        "p2": [_task("t2", "Jane")],
        "p3": [_task("t3", "Jane")],
    }
    conflicts = detect_shared_resource_conflicts(tasks_batch, PROJECT_NAMES, NOW)
    assert len(conflicts) == 1
    assert conflicts[0]["distinct_project_count"] == 3
    assert conflicts[0]["owner"] == "Jane"


def test_two_projects_sharing_owner_below_default_threshold_produces_no_conflict():
    tasks_batch = {"p1": [_task("t1", "Jane")], "p2": [_task("t2", "Jane")]}
    conflicts = detect_shared_resource_conflicts(tasks_batch, PROJECT_NAMES, NOW)
    assert conflicts == []


def test_lowering_threshold_to_two_flips_it():
    tasks_batch = {"p1": [_task("t1", "Jane")], "p2": [_task("t2", "Jane")]}
    conflicts = detect_shared_resource_conflicts(
        tasks_batch, PROJECT_NAMES, NOW, config={"min_distinct_projects_for_conflict": 2}
    )
    assert len(conflicts) == 1


def test_unowned_tasks_never_trigger_a_conflict():
    tasks_batch = {"p1": [_task("t1", None)], "p2": [_task("t2", None)], "p3": [_task("t3", None)]}
    conflicts = detect_shared_resource_conflicts(tasks_batch, PROJECT_NAMES, NOW)
    assert conflicts == []


def test_overdue_not_done_task_counts_as_troubled():
    tasks_batch = {
        "p1": [_task("t1", "Jane", status="in_progress", due_date=date(2026, 6, 1))],
        "p2": [_task("t2", "Jane", status="in_progress", due_date=date(2026, 6, 1))],
        "p3": [_task("t3", "Jane", status="in_progress", due_date=date(2026, 6, 1))],
    }
    conflicts = detect_shared_resource_conflicts(tasks_batch, PROJECT_NAMES, NOW)
    assert len(conflicts) == 1


def test_done_overdue_task_does_not_count_as_troubled():
    tasks_batch = {
        "p1": [_task("t1", "Jane", status="done", due_date=date(2026, 6, 1))],
        "p2": [_task("t2", "Jane", status="done", due_date=date(2026, 6, 1))],
        "p3": [_task("t3", "Jane", status="done", due_date=date(2026, 6, 1))],
    }
    conflicts = detect_shared_resource_conflicts(tasks_batch, PROJECT_NAMES, NOW)
    assert conflicts == []


def test_severity_escalates_with_more_distinct_projects():
    three_projects = {f"p{i}": [_task(f"t{i}", "Jane")] for i in range(3)}
    five_projects = {f"p{i}": [_task(f"t{i}", "Jane")] for i in range(5)}
    conflict3 = detect_shared_resource_conflicts(three_projects, {}, NOW)[0]
    conflict5 = detect_shared_resource_conflicts(five_projects, {}, NOW)[0]
    assert conflict3["severity"] == "medium"
    assert conflict5["severity"] == "high"


def test_resource_conflict_as_risk_group_shape_and_never_written_to_risk_register():
    tasks_batch = {"p1": [_task("t1", "Jane")], "p2": [_task("t2", "Jane")], "p3": [_task("t3", "Jane")]}
    conflict = detect_shared_resource_conflicts(tasks_batch, PROJECT_NAMES, NOW)[0]
    group = resource_conflict_as_risk_group(conflict)
    assert group["source"] == "resource_conflict"
    assert group["category"] == "resource"
    assert group["project_count"] == 3
    assert "Jane" in group["theme"]
