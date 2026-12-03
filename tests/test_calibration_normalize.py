import pytest

from calibration_pipeline.normalize import normalize_source

RAW_ISSUE = {
    "key": "FAKE-1",
    "created": "2026-01-05T10:00:00",
    "resolved": "2026-01-20T15:30:00",
    "reopen_count": 2,
    "comment_list": [
        {"author": "alice@example.test", "text": "hello", "created_at": "2026-01-06T09:00:00"},
    ],
    "label_list": ["backend", "urgent"],
    "links": ["FAKE-0"],
}


def test_normalize_produces_documented_common_shape():
    result = normalize_source("fake_source", [RAW_ISSUE])
    assert len(result) == 1
    normalized = result[0]
    assert set(normalized.keys()) == {
        "issue_id", "project_source", "created_at", "resolved_at", "reopened_count",
        "comments", "labels", "linked_issues",
    }


def test_normalize_field_renaming_is_correct():
    normalized = normalize_source("fake_source", [RAW_ISSUE])[0]
    assert normalized["issue_id"] == "FAKE-1"
    assert normalized["project_source"] == "fake_source"
    assert normalized["created_at"] == "2026-01-05T10:00:00"
    assert normalized["resolved_at"] == "2026-01-20T15:30:00"
    assert normalized["reopened_count"] == 2
    assert normalized["labels"] == ["backend", "urgent"]
    assert normalized["linked_issues"] == ["FAKE-0"]
    assert normalized["comments"] == [
        {"author": "alice@example.test", "text": "hello", "created_at": "2026-01-06T09:00:00"}
    ]


def test_normalize_unresolved_issue_has_none_resolved_at():
    raw = {**RAW_ISSUE, "resolved": None}
    normalized = normalize_source("fake_source", [raw])[0]
    assert normalized["resolved_at"] is None


def test_normalize_unknown_source_raises():
    with pytest.raises(ValueError):
        normalize_source("some_unregistered_source", [RAW_ISSUE])


JIRA_ANTONY_JR_RAW_ROW = {
    "id": "509942", "created": "2013-06-19 18:44:57", "description": "Some description",
    "key": "MODE-1966", "priority": "Major", "project": "MODE", "project_name": "ModeShape",
    "repositoryname": "JBOSS", "resolution": "Done", "resolved": "2013-06-19 23:58:50",
    "status": "Closed", "title": "Registering a repository...", "type": "Bug",
    "updated": "2013-10-24 17:18:09", "votes": "0", "watchers": "2",
    "assignee_id": "553", "reporter_id": "553",
}


def test_normalize_jira_antony_jr_produces_documented_common_shape():
    result = normalize_source("jira_antony_jr", [JIRA_ANTONY_JR_RAW_ROW])
    assert len(result) == 1
    normalized = result[0]
    assert set(normalized.keys()) == {
        "issue_id", "project_source", "created_at", "resolved_at", "reopened_count",
        "comments", "labels", "linked_issues",
    }


def test_normalize_jira_antony_jr_field_mapping():
    normalized = normalize_source("jira_antony_jr", [JIRA_ANTONY_JR_RAW_ROW])[0]
    assert normalized["issue_id"] == "MODE-1966"
    assert normalized["project_source"] == "jira_antony_jr"
    assert normalized["created_at"] == "2013-06-19 18:44:57"
    assert normalized["resolved_at"] == "2013-06-19 23:58:50"
    assert normalized["labels"] == ["Bug", "Major"]


def test_normalize_jira_antony_jr_documents_missing_dimensions_honestly():
    """This release asset has no reopen-history/comments/links columns at all -- these must
    default to empty/zero, never fabricated, and never silently claim data that doesn't exist."""
    normalized = normalize_source("jira_antony_jr", [JIRA_ANTONY_JR_RAW_ROW])[0]
    assert normalized["reopened_count"] == 0
    assert normalized["comments"] == []
    assert normalized["linked_issues"] == []


def test_normalize_jira_antony_jr_unresolved_issue_has_none_resolved_at():
    raw = {**JIRA_ANTONY_JR_RAW_ROW, "resolved": ""}
    normalized = normalize_source("jira_antony_jr", [raw])[0]
    assert normalized["resolved_at"] is None


HF_PM_LLM_RAW_ROW = {
    "project_id": "0", "project": "Project A", "task": "Task 5",
    "Cost Variance (CV)": "27079.48", "Schedule Variance (SV)": "4820.94",
    "description": "Manage project resources and ensure all team members are aligned.",
}


def test_normalize_hf_pm_llm_produces_documented_common_shape():
    result = normalize_source("hf_pm_llm_dataset", [HF_PM_LLM_RAW_ROW])
    assert len(result) == 1
    normalized = result[0]
    assert set(normalized.keys()) == {
        "issue_id", "project_source", "created_at", "resolved_at", "reopened_count",
        "comments", "labels", "linked_issues",
    }


def test_normalize_hf_pm_llm_documents_missing_dimensions_honestly():
    """This dataset is EVM variance data, not issue-tracker data -- no dates/reopen/comments/
    links concept exists at all. Must default, never fabricate."""
    normalized = normalize_source("hf_pm_llm_dataset", [HF_PM_LLM_RAW_ROW])[0]
    assert normalized["created_at"] is None
    assert normalized["resolved_at"] is None
    assert normalized["reopened_count"] == 0
    assert normalized["comments"] == []
    assert normalized["linked_issues"] == []
    assert normalized["labels"] == ["Project A"]


def test_normalize_hf_pm_llm_synthesizes_a_unique_issue_id():
    row_a = {**HF_PM_LLM_RAW_ROW, "task": "Task 5"}
    row_b = {**HF_PM_LLM_RAW_ROW, "task": "Task 3"}
    normalized = normalize_source("hf_pm_llm_dataset", [row_a, row_b])
    assert normalized[0]["issue_id"] != normalized[1]["issue_id"]
