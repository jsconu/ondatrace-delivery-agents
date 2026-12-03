"""Pure-contract tests; no connection to a host or persistence layer."""
from datetime import datetime, timezone
import uuid

import pytest

from pmo_agents.host_evidence import HostEvidenceError, stage_host_evidence

USER = str(uuid.UUID("00000000-0000-4000-8000-000000000001"))
ORG = str(uuid.UUID("00000000-0000-4000-8000-000000000002"))
PROJECT = str(uuid.UUID("00000000-0000-4000-8000-000000000003"))
OTHER = str(uuid.UUID("00000000-0000-4000-8000-000000000004"))
NOW = datetime(2026, 11, 11, 14, 0, tzinfo=timezone.utc)


def stage(**overrides):
    payload = {
        "host": "claude", "provider": "slack",
        "project_id": PROJECT, "observation": "The vendor moved testing to Friday.",
        "occurred_at": "2026-11-10T10:00:00-07:00",
        "source_id": "message-123", "source_url": "https://example.test/message/123",
    }
    payload.update(overrides)
    return stage_host_evidence(
        payload,
        authenticated_user_id=USER,
        authenticated_org_id=ORG,
        authorized_project_ids={PROJECT},
        received_at=NOW,
    )


def test_host_metadata_cannot_claim_verification_or_broader_visibility():
    result = stage()
    assert result["origin"] == "host_supplied"
    assert result["verification_status"] == "unverified_by_ondatrace"
    assert result["audience"] == "submitter_only"
    assert result["coverage_complete"] is False
    assert result["user_id"] == USER
    assert result["received_at"] == NOW.isoformat()
    assert result["occurred_at"] == "2026-11-10T17:00:00+00:00"
    for field, value in [
        ("verified", True), ("audience", "organization"), ("owner_user_id", OTHER),
        ("access_token", "secret"), ("coverage_complete", True),
    ]:
        with pytest.raises(HostEvidenceError):
            stage(**{field: value})


def test_membership_and_source_input_validation():
    with pytest.raises(HostEvidenceError):
        stage(project_id=OTHER)
    with pytest.raises(HostEvidenceError):
        stage(observation=" ")
    with pytest.raises(HostEvidenceError):
        stage(observation="x" * 3001)
    with pytest.raises(HostEvidenceError):
        stage(source_url="http://example.test/")
    with pytest.raises(HostEvidenceError):
        stage(source_url="https://user:pass@example.test/")
    with pytest.raises(HostEvidenceError):
        stage(occurred_at="2026-11-11T09:00:00")
    with pytest.raises(HostEvidenceError):
        stage(host="unknown-host")
    # A provider is now the tool's own name: known ones map to a stored group, others keep their name up front.
    assert stage(provider="Gmail")["provider"] == "google"
    assert stage(provider="Outlook")["provider"] == "microsoft"
    named = stage(provider="Asana")
    assert named["provider"] == "other" and named["observation"].startswith("(Asana) ")
    with pytest.raises(HostEvidenceError):
        stage(provider="")


def test_chatgpt_host_can_stage_evidence_without_exposing_it_to_org():
    result = stage(host="chatgpt", provider="jira", source_id=None, source_url=None, occurred_at=None)
    assert result["host"] == "chatgpt"
    assert result["source_id"] is None
    assert result["occurred_at"] is None
    assert result["audience"] == "submitter_only"


@pytest.mark.parametrize("bad_url", [
    "https://example.test/search?access_token=temporary-secret",
    "https://example.test/report?X-Amz-Signature=abc",
    "https://example.test/report?X-Goog-Credential=account",
    "https://example.test/report?api%5Fkey=abc",
    "https://example.test/callback?code=oauth-authorization-code",
    "https://example.test/#access_token=secret",
    "https://example.test:invalid/message",
])
def test_host_source_reference_rejects_credential_bearing_urls(bad_url):
    with pytest.raises(HostEvidenceError):
        stage(source_url=bad_url)


@pytest.mark.parametrize("safe_url", [
    "https://company.atlassian.net/browse/DEMO-42?issueKey=DEMO-42",
    "https://app.slack.com/archives/C123/p1731234567890000?thread_ts=1731234567",
    "https://example.test/project/42#comment-12",
])
def test_normal_ticket_and_message_source_links_remain_usable(safe_url):
    assert stage(source_url=safe_url)["source_url"] == safe_url
