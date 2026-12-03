"""Synthetic, hand-authored (no RNG) issue-tracker data for calibration pipeline tests -- matches
tests/fixtures/personas.py's literal-data convention. Deliberately varies reopen count, dependency
chain depth (via linked_issues), and tech-debt language density (using the exact phrase list Risk
Agent's own rubric uses, reused directly to avoid drift), plus realistic fake author identifiers so
redaction has something real to remove. Issues are ordered by ASCENDING reopened_count so a naive
"take first N" sampler visibly fails a spread test while a real stratified sampler passes.
"""

from __future__ import annotations

from pmo_agents.risk_agent.rubric import DEFAULT_THRESHOLDS

TECHDEBT_PHRASES = DEFAULT_THRESHOLDS["technical_debt_phrases"]


def _comment(author: str, text: str, created_at: str) -> dict:
    return {"author": author, "text": text, "created_at": created_at}


def build_fake_issues() -> list[dict]:
    """Already-normalized common-schema issues (issue_id/project_source/created_at/resolved_at/
    reopened_count/comments/labels/linked_issues) -- used directly by redact/sample/report tests,
    which operate downstream of normalize and don't need the raw Jira-flavored shape."""
    issues = []
    authors = [
        "alice.wong@example-corp.test", "bob.chen@example-corp.test",
        "carol.diaz@example-corp.test", "dave.kim@example-corp.test",
    ]

    # 10 issues, ascending reopened_count (0,0,0,1,1,1,2,2,3,3), a short dependency chain
    # (chain-1 -> chain-2 -> chain-3 -> chain-4), and varying tech-debt comment density.
    for i in range(10):
        reopened = [0, 0, 0, 1, 1, 1, 2, 2, 3, 3][i]
        issue_id = f"FAKE-{i + 1}"
        linked = []
        if 0 < i < 4:
            linked = [f"FAKE-{i}"]  # forms a chain among FAKE-2..FAKE-4

        comments = []
        author = authors[i % len(authors)]
        if i % 3 == 0:
            comments.append(_comment(author, "Looks fine, no concerns here.", f"2026-0{(i % 9) + 1}-01T09:00:00"))
        elif i % 3 == 1:
            comments.append(_comment(author, f"{TECHDEBT_PHRASES[0]} applied, will clean up later",
                                      f"2026-0{(i % 9) + 1}-02T09:00:00"))
        else:
            comments.append(_comment(author, f"{TECHDEBT_PHRASES[0]}, {TECHDEBT_PHRASES[1]} for now",
                                      f"2026-0{(i % 9) + 1}-03T09:00:00"))

        issues.append({
            "issue_id": issue_id,
            "project_source": "fake_source",
            "created_at": f"2026-01-0{(i % 9) + 1}T08:00:00",
            "resolved_at": f"2026-02-0{(i % 9) + 1}T08:00:00" if i % 2 == 0 else None,
            "reopened_count": reopened,
            "comments": comments,
            "labels": ["backend"] if i % 2 == 0 else ["frontend", "urgent"],
            "linked_issues": linked,
        })
    return issues
