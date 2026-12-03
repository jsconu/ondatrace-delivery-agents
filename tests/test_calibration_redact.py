import json

from calibration_pipeline.redact import redact_fixture, redact_issue

ISSUE = {
    "issue_id": "FAKE-1",
    "comments": [
        {"author": "alice.wong@example-corp.test", "text": "asked alice.wong@example-corp.test to review",
         "created_at": "2026-01-01T09:00:00"},
        {"author": "bob.chen@example-corp.test", "text": "looks fine", "created_at": "2026-01-02T09:00:00"},
    ],
}


def test_redact_removes_author_and_embedded_email_from_output():
    redacted = redact_issue("fake_source", ISSUE)
    dumped = json.dumps(redacted)
    assert "alice.wong@example-corp.test" not in dumped
    assert "bob.chen@example-corp.test" not in dumped


def test_redact_preserves_referential_consistency_via_stable_hash():
    redacted = redact_issue("fake_source", ISSUE)
    # alice.wong appears as both the structured author AND embedded in the comment text --
    # both should map to the identical pseudonym.
    author_hash = redacted["comments"][0]["author_hash"]
    assert author_hash in redacted["comments"][0]["text"]


def test_redact_same_identifier_same_source_produces_same_hash_across_calls():
    redacted_1 = redact_issue("fake_source", ISSUE)
    redacted_2 = redact_issue("fake_source", ISSUE)
    assert redacted_1["comments"][0]["author_hash"] == redacted_2["comments"][0]["author_hash"]


def test_redact_different_source_produces_different_hash_for_same_identifier():
    redacted_a = redact_issue("source_a", ISSUE)
    redacted_b = redact_issue("source_b", ISSUE)
    assert redacted_a["comments"][0]["author_hash"] != redacted_b["comments"][0]["author_hash"]


def test_redact_fixture_processes_every_issue():
    result = redact_fixture("fake_source", [ISSUE, {**ISSUE, "issue_id": "FAKE-2"}])
    assert len(result) == 2
    assert all("author_hash" in c for issue in result for c in issue["comments"])


def test_redact_no_author_yields_none_hash():
    issue = {"issue_id": "FAKE-3", "comments": [{"author": None, "text": "no author here", "created_at": None}]}
    redacted = redact_issue("fake_source", issue)
    assert redacted["comments"][0]["author_hash"] is None
