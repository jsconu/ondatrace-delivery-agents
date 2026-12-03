"""Normalizes a source file's raw rows into this app's own field names/vocabulary -- the single
place a source-file value becomes something the rest of pmo-agents understands. Pure, no DB.
"""

from __future__ import annotations

import re
from datetime import date, datetime

AGILE_TARGET_FIELDS = ["title", "description", "type", "effort_estimate", "customer_facing", "external_id"]
WATERFALL_TARGET_FIELDS = [
    "title", "owner", "status", "due_date", "planned_start_date", "is_milestone", "external_id",
    "parent_id", "outline_level",
]
# parent_id (the parent row's own ID, as in the external_id column) or outline_level (1 for a
# phase, 2 for a deliverable, 3 for a task -- MS Project's "Outline Level", a Smartsheet indent)
# puts each task under its parent line on the layered schedule. Either is optional.
# external_id is the source file's own stable row identifier (e.g. Jira's "Issue key", Azure
# DevOps' "ID") -- mapping it is what makes a later refresh update matching rows in place instead
# of duplicating them (see tools.py). Optional, like every field except title -- a row with no
# external_id mapped simply creates fresh on every import.

_TRUTHY = {"yes", "true", "1", "x", "y"}

_DATE_FORMATS = [
    "%Y-%m-%d",       # ISO
    "%m/%d/%Y",       # MM/DD/YYYY
    "%m/%d/%y",
    "%d-%b-%Y",       # DD-Mon-YYYY
    "%d-%b-%y",
    "%b %d, %Y",
]


class MissingRequiredMappingError(ValueError):
    """title (both modes) has no mapped source column -- the one field this app treats as
    required, since nothing downstream has a sensible default for a blank title."""


def _coerce_str(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _parse_date(value) -> date | None:
    """A date-shaped column that doesn't actually contain a parseable date just leaves the field
    None rather than raising -- a single bad cell shouldn't abort the whole import."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    # A staged XLSX cell that was originally a real datetime round-trips through jsonb as an
    # ISO-8601 string (possibly with a time component, e.g. "2024-01-15T00:00:00") -- try that
    # shape first before the plain-date format list below.
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _coerce_truthy(value) -> bool:
    return _coerce_str(value).lower() in _TRUTHY


def _coerce_level(value) -> int | None:
    """An outline level as a positive whole number ("2", 2, 2.0), or None when blank or unreadable."""
    text = _coerce_str(value)
    try:
        level = int(float(text))
    except ValueError:
        return None
    return level if level >= 0 else None


def apply_mapping(
    raw_rows: list[dict], column_map: dict[str, str], mode: str, type_value_map: dict | None = None,
) -> list[dict]:
    """column_map: {target_field: source_header}. Returns normalized dicts using this app's own
    field names/vocabulary. Raises MissingRequiredMappingError if `title` isn't mapped."""
    source_title_header = column_map.get("title")
    if not source_title_header:
        raise MissingRequiredMappingError("You must map a column to Title before importing.")

    target_fields = AGILE_TARGET_FIELDS if mode == "agile" else WATERFALL_TARGET_FIELDS
    type_value_map = type_value_map or {}

    records: list[dict] = []
    for raw_row in raw_rows:
        title = _coerce_str(raw_row.get(source_title_header))
        if not title:
            continue

        record: dict = {"title": title}
        record["external_id"] = _coerce_str(raw_row.get(column_map.get("external_id"))) or None

        if mode == "agile":
            record["description"] = _coerce_str(raw_row.get(column_map.get("description"))) or None
            raw_type = _coerce_str(raw_row.get(column_map.get("type"))).lower()
            record["type"] = type_value_map.get(raw_type, raw_type) if raw_type else "story"
            if record["type"] not in ("epic", "story", "task"):
                record["type"] = "story"
            record["effort_estimate"] = _coerce_str(raw_row.get(column_map.get("effort_estimate"))) or None
            record["customer_facing"] = _coerce_truthy(raw_row.get(column_map.get("customer_facing")))
        else:
            record["owner"] = _coerce_str(raw_row.get(column_map.get("owner"))) or None
            status = _coerce_str(raw_row.get(column_map.get("status"))) or None
            record["status"] = status.lower().replace(" ", "_") if status else "not_started"
            record["due_date"] = _parse_date(raw_row.get(column_map.get("due_date")))
            record["planned_start_date"] = _parse_date(raw_row.get(column_map.get("planned_start_date")))
            record["is_milestone"] = _coerce_truthy(raw_row.get(column_map.get("is_milestone")))
            record["parent_id"] = _coerce_str(raw_row.get(column_map.get("parent_id"))) or None
            record["outline_level"] = _coerce_level(raw_row.get(column_map.get("outline_level")))

        for field in target_fields:
            record.setdefault(field, None)

        records.append(record)

    return records
