"""Deterministic capacity-aware resource-conflict detection -- pure, no DB/LLM (Phase 36).
Augments, not replaces, resource_conflicts.py's own troubled-task-based signal: that one needs no
magnitude data (works from day one, on any project), this one needs real resource_allocations rows
but gives a genuine workload-over-commitment signal that binary "has a troubled task" cannot --
someone can be over-allocated across projects with zero blocked/overdue tasks in any single one.
"""

from __future__ import annotations

DEFAULT_THRESHOLDS = {"capacity_conflict_threshold_hours": 40}


def detect_capacity_conflicts(
    allocations_by_person: dict[str, list[dict]], config: dict | None = None,
) -> list[dict]:
    """"Conflict" = one person's summed hours_per_week, across all their concurrent allocations
    (across any number of projects, including just 2 -- unlike resource_conflicts.py's hardcoded
    floor of 3 distinct projects, capacity conflicts are just as real between exactly 2), exceeding
    a configurable threshold (default 40 hrs/week)."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    threshold = cfg["capacity_conflict_threshold_hours"]

    conflicts = []
    for group_key, allocations in allocations_by_person.items():
        total_hours = sum(float(a["hours_per_week"]) for a in allocations)
        if total_hours <= threshold:
            continue
        person_name = allocations[0].get("person_name") or group_key
        identity_key = allocations[0].get("person_identity_key") or group_key
        conflicts.append(
            {
                "conflict_key": f"capacity_conflict:{identity_key}",
                "person_name": person_name,
                "projects": [
                    {
                        "project_id": str(a["project_id"]),
                        "project_name": a.get("project_name", str(a["project_id"])),
                        "hours_per_week": float(a["hours_per_week"]),
                    }
                    for a in allocations
                ],
                "total_hours_per_week": total_hours,
                "distinct_project_count": len({str(a["project_id"]) for a in allocations}),
                "severity": "high" if total_hours >= threshold * 1.5 else "medium",
            }
        )
    return conflicts


def capacity_conflict_as_risk_group(conflict: dict) -> dict:
    """Converts a conflict into a synthetic risk-group-shaped entry for
    top_risks_across_portfolio -- mirrors resource_conflicts.py::resource_conflict_as_risk_group's
    own conversion exactly, just a different source tag and member shape."""
    return {
        "group_key": conflict["conflict_key"],
        "severity": conflict["severity"],
        "category": "resource",
        "projects": conflict["projects"],
        "project_count": conflict["distinct_project_count"],
        "theme": (
            f"'{conflict['person_name']}' is allocated {conflict['total_hours_per_week']:.0f} "
            f"hrs/week across {conflict['distinct_project_count']} projects"
        ),
        "source": "capacity_conflict",
    }
