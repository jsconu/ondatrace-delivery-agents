"""Plane work item files. Keep the same small preview for JSON and CSV."""
from __future__ import annotations

import json
from datetime import date

# Plane v1.5.3 IssueExportSerializer and CSVFormatter (plane/utils/porters).
COLUMNS = ("Project Identifier", "Identifier", "Name", "State Name", "Assignees",
           "Start Date", "Target Date", "Parent", "Estimate")
SIGNATURE = {"Project Identifier", "Identifier", "Name", "State Name", "Target Date"}
PROFILE = {
    "display_name": "Plane export",
    "signature_headers": SIGNATURE,
    "agile": {"title": "Name", "external_id": "Identifier", "effort_estimate": "Estimate"},
    "waterfall": {
        "title": "Name", "external_id": "Identifier", "owner": "Assignees",
        "status": "State Name", "planned_start_date": "Start Date",
        "due_date": "Target Date", "parent_id": "Parent",
    },
}


class InvalidPlaneExport(ValueError):
    """The export cannot be mapped safely. Never echo source values."""


def _text(value):
    if value is None:
        return ""
    if not isinstance(value, str) or "\x00" in value:
        raise InvalidPlaneExport()
    return value.strip()


def _names(value):
    if isinstance(value, str):
        if not value.strip():
            return ""
        value = json.loads(value)
    if not isinstance(value, list):
        raise InvalidPlaneExport()
    return ", ".join(name for name in map(_text, value) if name)


def plane_rows(rows: list, *, csv_input: bool) -> tuple[list[str], list[dict]]:
    """Return only supported columns. A file represents one project in one workspace."""
    result = []
    identifiers = set()
    project = None
    for row in rows:
        if not isinstance(row, dict) or None in row:
            raise InvalidPlaneExport()
        item = {}
        for column in COLUMNS:
            key = column if csv_input else column.lower().replace(" ", "_")
            if column in SIGNATURE and key not in row:
                raise InvalidPlaneExport()
            value = row.get(key)
            if column == "Assignees" and value is not None:
                value = _names(value)
            if column == "Estimate" and type(value) in (int, float):
                value = str(value)
            item[column] = _text(value)
        prefix, identifier = item["Project Identifier"], item["Identifier"]
        if not prefix or not item["Name"] or not item["State Name"]:
            raise InvalidPlaneExport()
        if project is not None and prefix != project:
            raise InvalidPlaneExport()
        project = prefix
        if identifier in identifiers or not identifier.startswith(prefix + "-") or not identifier[len(prefix)+1:].isdigit():
            raise InvalidPlaneExport()
        identifiers.add(identifier)
        for key in ("Start Date", "Target Date"):
            if item[key]:
                item[key] = date.fromisoformat(item[key]).isoformat()
        result.append(item)
    return list(COLUMNS), result
