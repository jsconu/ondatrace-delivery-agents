"""Transforms each source's raw format into doc 08's common calibration-fixture schema:
{issue_id, project_source, created_at, resolved_at, reopened_count, comments[], labels[],
linked_issues[]}. NORMALIZERS is a string-keyed dict-of-functions (matches
connectors.registry.CONNECTOR_FACTORIES's shape) -- adding a real source's normalizer later is
purely additive.
"""

from __future__ import annotations

from typing import Callable


def normalize_fake_issue(raw: dict, source_name: str) -> dict:
    return {
        "issue_id": raw["key"],
        "project_source": source_name,
        "created_at": raw["created"],
        "resolved_at": raw.get("resolved"),
        "reopened_count": raw.get("reopen_count", 0),
        "comments": [
            {"author": c.get("author"), "text": c.get("text", ""), "created_at": c.get("created_at")}
            for c in raw.get("comment_list", [])
        ],
        "labels": list(raw.get("label_list", [])),
        "linked_issues": list(raw.get("links", [])),
    }


def normalize_jira_antony_jr_issue(raw: dict, source_name: str) -> dict:
    """Real dataset's raw CSV columns: id, created, description, key, priority, project,
    project_name, repositoryname, resolution, resolved, status, title, type, updated, votes,
    watchers, assignee_id, reporter_id -- verified directly from the downloaded file's header.

    Documented, not fabricated, gaps: this release asset has no reopen-history/changelog (just a
    current-state snapshot) and no comments/issue-links columns at all, unlike what the repo's own
    README describes being available in the wider dataset (issue comments are mentioned there but
    aren't in this particular release file). reopened_count defaults to 0 (not "confirmed zero
    reopens" -- "not tracked in this file"); comments/linked_issues are empty for the same reason.
    labels uses the two real categorical fields this file DOES have (type, priority) rather than
    nothing, so label_frequency in the calibration report still reflects real data.
    """
    labels = [v for v in (raw.get("type"), raw.get("priority")) if v]
    return {
        "issue_id": raw["key"],
        "project_source": source_name,
        "created_at": raw.get("created"),
        "resolved_at": raw.get("resolved") or None,
        "reopened_count": 0,
        "comments": [],
        "labels": labels,
        "linked_issues": [],
    }


def normalize_hf_pm_llm_issue(raw: dict, source_name: str) -> dict:
    """Real dataset's raw CSV columns: project_id, project, task, Cost Variance (CV),
    Schedule Variance (SV), description -- verified directly from the downloaded file.

    This is EVM (earned value management) variance data, not issue-tracker data -- there is no
    issue_id/created_at/resolved_at/reopened_count/comments/linked_issues concept in the source at
    all. issue_id is SYNTHESIZED from project_id+project+task (not a real external identifier,
    since none exists); labels holds the project name, the one real categorical field available.
    The actual CV/SV numbers this dataset is really about aren't part of the common schema and
    don't appear here -- read the fixture file directly if those figures matter."""
    project = raw.get("project", "")
    task = raw.get("task", "")
    project_id = raw.get("project_id", "")
    return {
        "issue_id": f"{project_id}:{project}:{task}",
        "project_source": source_name,
        "created_at": None,
        "resolved_at": None,
        "reopened_count": 0,
        "comments": [],
        "labels": [project] if project else [],
        "linked_issues": [],
    }


NORMALIZERS: dict[str, Callable[[dict, str], dict]] = {
    "fake_source": normalize_fake_issue,
    "jira_antony_jr": normalize_jira_antony_jr_issue,
    "hf_pm_llm_dataset": normalize_hf_pm_llm_issue,
}


def normalize_source(source_name: str, raw_issues: list[dict]) -> list[dict]:
    normalizer = NORMALIZERS.get(source_name)
    if normalizer is None:
        raise ValueError(f"no normalizer registered for source {source_name!r}")
    return [normalizer(r, source_name) for r in raw_issues]
