from pmo_agents.comms_agent.guardrails import (
    derive_project_id,
    requires_severity_acknowledgment,
    validate_acknowledgment,
)


def test_off_track_status_requires_acknowledgment():
    records = [{"source_type": "status", "source_id": "s1", "overall_status": "off_track"}]
    req = requires_severity_acknowledgment(records)
    assert req.required is True
    assert req.findings == [{"source_type": "status", "source_id": "s1", "classification": "off_track"}]


def test_on_track_status_does_not_require_acknowledgment():
    records = [{"source_type": "status", "source_id": "s1", "overall_status": "on_track"}]
    req = requires_severity_acknowledgment(records)
    assert req.required is False
    assert req.findings == []


def test_open_high_severity_risk_requires_acknowledgment():
    records = [{"source_type": "risk", "source_id": "r1", "severity": "high", "still_open": True}]
    req = requires_severity_acknowledgment(records)
    assert req.required is True
    assert req.findings[0]["classification"] == "high"


def test_closed_high_severity_risk_does_not_require_acknowledgment():
    records = [{"source_type": "risk", "source_id": "r1", "severity": "high", "still_open": False}]
    req = requires_severity_acknowledgment(records)
    assert req.required is False


def test_low_severity_risk_does_not_require_acknowledgment():
    records = [{"source_type": "risk", "source_id": "r1", "severity": "low", "still_open": True}]
    req = requires_severity_acknowledgment(records)
    assert req.required is False


def test_open_high_severity_issue_requires_acknowledgment():
    records = [{"source_type": "issue", "source_id": "i1", "severity": "high", "status": "open"}]
    req = requires_severity_acknowledgment(records)
    assert req.required is True
    assert req.findings[0]["classification"] == "high"


def test_resolved_high_severity_issue_does_not_require_acknowledgment():
    records = [{"source_type": "issue", "source_id": "i1", "severity": "high", "status": "resolved"}]
    req = requires_severity_acknowledgment(records)
    assert req.required is False


def test_low_severity_issue_does_not_require_acknowledgment():
    records = [{"source_type": "issue", "source_id": "i1", "severity": "low", "status": "open"}]
    req = requires_severity_acknowledgment(records)
    assert req.required is False


def test_portfolio_attention_needed_requires_acknowledgment():
    records = [{"source_type": "portfolio", "source_id": "p1", "attention_needed": [{"project": "X"}]}]
    req = requires_severity_acknowledgment(records)
    assert req.required is True
    assert req.findings[0]["classification"] == "attention_needed"


def test_portfolio_empty_attention_needed_does_not_require_acknowledgment():
    records = [{"source_type": "portfolio", "source_id": "p1", "attention_needed": []}]
    req = requires_severity_acknowledgment(records)
    assert req.required is False


def test_validate_acknowledgment_correct_passes():
    req = requires_severity_acknowledgment(
        [{"source_type": "status", "source_id": "s1", "overall_status": "off_track"}]
    )
    ok, error = validate_acknowledgment(
        req, [{"source_type": "status", "source_id": "s1", "classification": "off_track"}]
    )
    assert ok is True
    assert error is None


def test_validate_acknowledgment_missing_fails():
    req = requires_severity_acknowledgment(
        [{"source_type": "status", "source_id": "s1", "overall_status": "off_track"}]
    )
    ok, error = validate_acknowledgment(req, None)
    assert ok is False
    assert error is not None


def test_validate_acknowledgment_wrong_classification_fails():
    req = requires_severity_acknowledgment(
        [{"source_type": "status", "source_id": "s1", "overall_status": "off_track"}]
    )
    ok, error = validate_acknowledgment(
        req, [{"source_type": "status", "source_id": "s1", "classification": "at_risk"}]
    )
    assert ok is False
    assert "expected 'off_track'" in error


def test_validate_acknowledgment_wrong_source_id_fails():
    req = requires_severity_acknowledgment(
        [{"source_type": "status", "source_id": "s1", "overall_status": "off_track"}]
    )
    ok, error = validate_acknowledgment(
        req, [{"source_type": "status", "source_id": "wrong-id", "classification": "off_track"}]
    )
    assert ok is False


def test_validate_acknowledgment_extra_irrelevant_acks_do_not_cause_failure():
    req = requires_severity_acknowledgment(
        [{"source_type": "status", "source_id": "s1", "overall_status": "off_track"}]
    )
    ok, error = validate_acknowledgment(
        req,
        [
            {"source_type": "status", "source_id": "s1", "classification": "off_track"},
            {"source_type": "risk", "source_id": "r99", "classification": "high"},
        ],
    )
    assert ok is True


def test_validate_acknowledgment_not_required_passes_with_none():
    req = requires_severity_acknowledgment([{"source_type": "status", "source_id": "s1", "overall_status": "on_track"}])
    ok, error = validate_acknowledgment(req, None)
    assert ok is True


def test_derive_project_id_single_shared_id():
    records = [
        {"source_type": "status", "source_id": "s1", "project_id": "p1"},
        {"source_type": "risk", "source_id": "r1", "project_id": "p1"},
    ]
    assert derive_project_id(records) == "p1"


def test_derive_project_id_portfolio_only_returns_none():
    records = [{"source_type": "portfolio", "source_id": "pf1"}]
    assert derive_project_id(records) is None


def test_derive_project_id_disagreeing_ids_returns_none():
    records = [
        {"source_type": "status", "source_id": "s1", "project_id": "p1"},
        {"source_type": "status", "source_id": "s2", "project_id": "p2"},
    ]
    assert derive_project_id(records) is None
