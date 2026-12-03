from datetime import date

import pytest

from pmo_agents.project_import.mapping import MissingRequiredMappingError, apply_mapping


def test_apply_mapping_agile_maps_title_description_type():
    raw_rows = [{"Summary": "Build the thing", "Description": "d1", "Issue Type": "Story"}]
    records = apply_mapping(
        raw_rows, {"title": "Summary", "description": "Description", "type": "Issue Type"}, "agile"
    )
    assert records == [{
        "title": "Build the thing", "external_id": None, "description": "d1", "type": "story",
        "effort_estimate": None, "customer_facing": False,
    }]


def test_apply_mapping_agile_unrecognized_type_defaults_to_story():
    raw_rows = [{"Summary": "Whatever", "Issue Type": "Something weird"}]
    records = apply_mapping(raw_rows, {"title": "Summary", "type": "Issue Type"}, "agile")
    assert records[0]["type"] == "story"


def test_apply_mapping_agile_uses_type_value_map():
    raw_rows = [{"Summary": "Whatever", "Issue Type": "Bug"}]
    records = apply_mapping(
        raw_rows, {"title": "Summary", "type": "Issue Type"}, "agile",
        type_value_map={"bug": "task"},
    )
    assert records[0]["type"] == "task"


def test_apply_mapping_waterfall_maps_owner_status_dates():
    raw_rows = [{
        "Task Name": "Ship it", "Resource Names": "Jane", "State": "In Progress",
        "Start": "2026-01-01", "Finish": "01/15/2026",
    }]
    records = apply_mapping(
        raw_rows,
        {"title": "Task Name", "owner": "Resource Names", "status": "State",
         "planned_start_date": "Start", "due_date": "Finish"},
        "waterfall",
    )
    assert records[0]["owner"] == "Jane"
    assert records[0]["status"] == "in_progress"
    assert records[0]["planned_start_date"] == date(2026, 1, 1)
    assert records[0]["due_date"] == date(2026, 1, 15)


def test_apply_mapping_waterfall_malformed_date_leaves_field_none():
    raw_rows = [{"Task Name": "Ship it", "Finish": "not-a-date"}]
    records = apply_mapping(raw_rows, {"title": "Task Name", "due_date": "Finish"}, "waterfall")
    assert records[0]["due_date"] is None


def test_apply_mapping_waterfall_is_milestone_truthy_coercion():
    raw_rows = [
        {"Task Name": "M1", "Milestone": "Yes"},
        {"Task Name": "M2", "Milestone": "TRUE"},
        {"Task Name": "M3", "Milestone": "1"},
        {"Task Name": "T1", "Milestone": "No"},
        {"Task Name": "T2", "Milestone": ""},
    ]
    records = apply_mapping(raw_rows, {"title": "Task Name", "is_milestone": "Milestone"}, "waterfall")
    flags = {r["title"]: r["is_milestone"] for r in records}
    assert flags["M1"] is True
    assert flags["M2"] is True
    assert flags["M3"] is True
    assert flags["T1"] is False
    assert flags["T2"] is False


def test_apply_mapping_requires_title_mapping():
    with pytest.raises(MissingRequiredMappingError):
        apply_mapping([{"Summary": "x"}], {}, "agile")


def test_apply_mapping_skips_rows_with_blank_title():
    raw_rows = [{"Summary": "Real row"}, {"Summary": ""}, {"Summary": "   "}]
    records = apply_mapping(raw_rows, {"title": "Summary"}, "agile")
    assert len(records) == 1
    assert records[0]["title"] == "Real row"


def test_apply_mapping_external_id_maps_and_defaults_to_none():
    raw_rows = [{"Summary": "A", "Issue key": "PROJ-1"}, {"Summary": "B"}]
    records = apply_mapping(raw_rows, {"title": "Summary", "external_id": "Issue key"}, "agile")
    assert records[0]["external_id"] == "PROJ-1"
    assert records[1]["external_id"] is None
