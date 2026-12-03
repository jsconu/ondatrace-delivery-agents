from pmo_agents.portfolio_agent.capacity_conflicts import (
    capacity_conflict_as_risk_group,
    detect_capacity_conflicts,
)


def _allocation(project_id, project_name, hours):
    return {"project_id": project_id, "project_name": project_name, "hours_per_week": hours}


def test_over_threshold_person_flagged_medium():
    allocations_by_person = {
        "Jane Doe": [_allocation("p1", "Project A", 25), _allocation("p2", "Project B", 20)],
    }
    conflicts = detect_capacity_conflicts(allocations_by_person)
    assert len(conflicts) == 1
    assert conflicts[0]["person_name"] == "Jane Doe"
    assert conflicts[0]["total_hours_per_week"] == 45
    assert conflicts[0]["distinct_project_count"] == 2
    assert conflicts[0]["severity"] == "medium"


def test_severely_over_threshold_person_flagged_high():
    allocations_by_person = {
        "Jane Doe": [_allocation("p1", "Project A", 40), _allocation("p2", "Project B", 40)],
    }
    conflicts = detect_capacity_conflicts(allocations_by_person)
    assert conflicts[0]["severity"] == "high"


def test_under_threshold_person_not_flagged():
    allocations_by_person = {"Jane Doe": [_allocation("p1", "Project A", 20)]}
    assert detect_capacity_conflicts(allocations_by_person) == []


def test_exactly_at_threshold_not_flagged():
    allocations_by_person = {"Jane Doe": [_allocation("p1", "Project A", 40)]}
    assert detect_capacity_conflicts(allocations_by_person) == []


def test_conflict_can_fire_with_only_two_projects_unlike_resource_conflicts():
    allocations_by_person = {
        "Jane Doe": [_allocation("p1", "Project A", 25), _allocation("p2", "Project B", 20)],
    }
    conflicts = detect_capacity_conflicts(allocations_by_person)
    assert conflicts[0]["distinct_project_count"] == 2


def test_config_override_changes_threshold_outcome():
    allocations_by_person = {"Jane Doe": [_allocation("p1", "Project A", 20)]}
    assert detect_capacity_conflicts(allocations_by_person) == []
    conflicts = detect_capacity_conflicts(
        allocations_by_person, config={"capacity_conflict_threshold_hours": 10},
    )
    assert len(conflicts) == 1


def test_capacity_conflict_as_risk_group_shape():
    allocations_by_person = {
        "Jane Doe": [_allocation("p1", "Project A", 25), _allocation("p2", "Project B", 20)],
    }
    conflict = detect_capacity_conflicts(allocations_by_person)[0]
    group = capacity_conflict_as_risk_group(conflict)
    assert group["source"] == "capacity_conflict"
    assert group["severity"] == "medium"
    assert group["project_count"] == 2
    assert "Jane Doe" in group["theme"]
    assert "45" in group["theme"]



def test_capacity_conflict_uses_stable_identity_but_keeps_display_name():
    allocations_by_person = {
        "Alex Smith <alex@example.com>": [
            {**_allocation("p1", "Project A", 25), "person_name": "Alex Smith", "person_identity_key": "email:alex@example.com"},
            {**_allocation("p2", "Project B", 20), "person_name": "Alexander Smith", "person_identity_key": "email:alex@example.com"},
        ],
    }
    conflict = detect_capacity_conflicts(allocations_by_person)[0]
    assert conflict["person_name"] == "Alex Smith"
    assert conflict["conflict_key"] == "capacity_conflict:email:alex@example.com"
