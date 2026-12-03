import csv
import json

from calibration_pipeline.raw_loaders import (
    load_fake_source_json,
    load_hf_pm_llm_dataset_csv,
    load_jira_antony_jr_csv,
    load_raw,
)

CSV_HEADER = [
    "id", "created", "description", "key", "priority", "project", "project_name",
    "repositoryname", "resolution", "resolved", "status", "title", "type", "updated",
    "votes", "watchers", "assignee_id", "reporter_id",
]


def _write_csv(path, n_rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADER)
        writer.writeheader()
        for i in range(n_rows):
            writer.writerow({
                "id": str(i), "created": "2013-01-01T00:00:00", "description": f"desc {i}",
                "key": f"PROJ-{i}", "priority": "Major", "project": "PROJ",
                "project_name": "Project", "repositoryname": "APACHE", "resolution": "Fixed",
                "resolved": "2013-02-01T00:00:00", "status": "Closed", "title": f"Title {i}",
                "type": "Bug", "updated": "2013-02-01T00:00:00", "votes": "0", "watchers": "1",
                "assignee_id": "1", "reporter_id": "1",
            })


def test_load_fake_source_json_reads_the_expected_file(tmp_path):
    raw_dir = tmp_path / "fake_source"
    raw_dir.mkdir()
    (raw_dir / "issues.json").write_text(json.dumps([{"key": "A-1"}]), encoding="utf-8")

    result = load_fake_source_json(raw_dir)
    assert result == [{"key": "A-1"}]


def test_load_jira_antony_jr_csv_returns_all_rows_when_under_max(tmp_path):
    raw_dir = tmp_path / "jira_antony_jr"
    raw_dir.mkdir()
    _write_csv(raw_dir / "jira_issues.csv", 10)

    rows = load_jira_antony_jr_csv(raw_dir, max_rows=50)
    assert len(rows) == 10
    assert {r["key"] for r in rows} == {f"PROJ-{i}" for i in range(10)}


def test_load_jira_antony_jr_csv_reservoir_samples_when_over_max(tmp_path):
    raw_dir = tmp_path / "jira_antony_jr"
    raw_dir.mkdir()
    _write_csv(raw_dir / "jira_issues.csv", 1000)

    rows = load_jira_antony_jr_csv(raw_dir, max_rows=50)
    assert len(rows) == 50
    # every selected row is a real row from the file, not fabricated
    assert all(r["key"].startswith("PROJ-") for r in rows)


def test_load_jira_antony_jr_csv_is_deterministic_across_runs(tmp_path):
    raw_dir = tmp_path / "jira_antony_jr"
    raw_dir.mkdir()
    _write_csv(raw_dir / "jira_issues.csv", 1000)

    rows_1 = load_jira_antony_jr_csv(raw_dir, max_rows=50)
    rows_2 = load_jira_antony_jr_csv(raw_dir, max_rows=50)
    assert [r["key"] for r in rows_1] == [r["key"] for r in rows_2]


def test_load_hf_pm_llm_dataset_csv_reads_all_rows(tmp_path):
    raw_dir = tmp_path / "hf_pm_llm_dataset"
    raw_dir.mkdir()
    header = ["project_id", "project", "task", "Cost Variance (CV)", "Schedule Variance (SV)", "description"]
    with open(raw_dir / "projectmanagementllm_dataset.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        writer.writerow({
            "project_id": "0", "project": "Project A", "task": "Task 5",
            "Cost Variance (CV)": "27079.48", "Schedule Variance (SV)": "4820.94",
            "description": "Manage project resources.",
        })

    rows = load_hf_pm_llm_dataset_csv(raw_dir)
    assert len(rows) == 1
    assert rows[0]["project"] == "Project A"
    assert rows[0]["Cost Variance (CV)"] == "27079.48"


def test_load_raw_dispatches_by_source_name(tmp_path):
    raw_dir = tmp_path / "fake_source"
    raw_dir.mkdir()
    (raw_dir / "issues.json").write_text(json.dumps([{"key": "A-1"}]), encoding="utf-8")

    result = load_raw("fake_source", raw_dir)
    assert result == [{"key": "A-1"}]


def test_load_raw_unknown_source_raises(tmp_path):
    import pytest
    with pytest.raises(ValueError):
        load_raw("some_unregistered_source", tmp_path)
