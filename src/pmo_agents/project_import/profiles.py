"""Column suggestions for review before import. Plane uses its published export schema.
Jira, Azure DevOps and MS Project use typical headers. Other files use manual mapping.
"""

from __future__ import annotations

from .plane import PROFILE as PLANE_PROFILE

KNOWN_PROFILES: dict[str, dict] = {
    "plane": PLANE_PROFILE,
    "jira": {
        "display_name": "Jira export",
        "signature_headers": {"Issue key", "Issue Type", "Summary"},
        "agile": {"title": "Summary", "description": "Description", "type": "Issue Type", "external_id": "Issue key"},
        "waterfall": {
            "title": "Summary", "owner": "Assignee", "status": "Status", "due_date": "Due date",
            "external_id": "Issue key",
        },
        "type_value_map": {
            "epic": "epic", "story": "story", "task": "task", "bug": "task", "sub-task": "task",
        },
    },
    "azure_devops": {
        "display_name": "Azure DevOps export",
        "signature_headers": {"ID", "Work Item Type", "Title", "State"},
        "agile": {"title": "Title", "description": "Description", "type": "Work Item Type", "external_id": "ID"},
        "waterfall": {
            "title": "Title", "owner": "Assigned To", "status": "State", "due_date": "Target Date",
            "external_id": "ID",
        },
        "type_value_map": {
            "epic": "epic", "feature": "epic", "user story": "story", "task": "task", "bug": "task",
        },
    },
    "ms_project": {
        "display_name": "MS Project export",
        "signature_headers": {"Task Name", "Duration", "Predecessors"},
        # No agile mapping offered -- MS Project exports are inherently schedule-shaped.
        "waterfall": {
            "title": "Task Name", "owner": "Resource Names", "due_date": "Finish",
            "planned_start_date": "Start", "is_milestone": "Milestone", "outline_level": "Outline Level",
        },
    },
}


def detect_profile(headers: list[str]) -> str | None:
    """A profile matches when its full signature_headers set is a subset of the file's own
    headers -- majority-match risks a false positive; requiring every signature header keeps this
    a genuinely confident guess, always overridable in the mapper regardless."""
    header_set = set(headers)
    for name, profile in KNOWN_PROFILES.items():
        if profile["signature_headers"] <= header_set:
            return name
    return None
