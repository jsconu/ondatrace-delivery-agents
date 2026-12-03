"""Known-tool "smart" pre-fill for Jira, Azure DevOps, and MS Project -- their default CSV/Excel
exports have fairly standard column names, so a recognized header row can pre-suggest a mapping
the user still confirms/adjusts before importing. Monday and Smartsheet exports are fully custom
per board and always go through the same plain manual mapper everyone else gets.

Stated caveat: these three profiles are built from general knowledge of each tool's default
export shape, not verified against a live export from any of them. The manual mapper is the real,
always-available fallback if a profile's guess is wrong or a tool changes its export format later.
"""

from __future__ import annotations

KNOWN_PROFILES: dict[str, dict] = {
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
