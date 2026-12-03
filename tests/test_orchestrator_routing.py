"""Fully deterministic, no DB, no LLM. classify_trigger validates structured event dicts;
check_freshness proves the reuse-by-import from Portfolio Agent's staleness logic stayed wired
correctly; resolve_conflict proves the one fixed conflict-resolution rule.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from pmo_agents.orchestrator_agent import routing
from pmo_agents.portfolio_agent.aggregation import DEFAULT_THRESHOLDS as STALENESS_DEFAULTS
from pmo_agents.portfolio_agent.aggregation import classify_project_staleness


# --- classify_trigger ---------------------------------------------------------------------

@pytest.mark.parametrize(
    "event",
    [
        {"trigger_type": "new_project", "org_id": "o1", "stakeholder_message": "hi"},
        {"trigger_type": "scheduled_cycle", "org_id": "o1"},
        {"trigger_type": "status_query", "org_id": "o1", "project_id": "p1"},
        {"trigger_type": "portfolio_view", "org_id": "o1"},
    ],
)
def test_classify_trigger_valid_cases(event):
    assert routing.classify_trigger(event) == event["trigger_type"]


@pytest.mark.parametrize(
    "event",
    [
        {"trigger_type": "new_project", "org_id": "o1"},  # missing stakeholder_message
        {"trigger_type": "status_query", "org_id": "o1"},  # missing project_id
        {"trigger_type": "scheduled_cycle"},  # missing org_id
    ],
)
def test_classify_trigger_missing_required_field(event):
    with pytest.raises(ValueError, match="missing required field"):
        routing.classify_trigger(event)


def test_classify_trigger_unknown_type():
    with pytest.raises(ValueError, match="unknown or missing trigger_type"):
        routing.classify_trigger({"trigger_type": "carrier_pigeon", "org_id": "o1"})


def test_classify_trigger_no_escalation_type():
    # Deliberately unsupported -- escalation is handled synchronously within a workflow call,
    # not as an independently-classified trigger (no async poller exists in this pass).
    with pytest.raises(ValueError):
        routing.classify_trigger({"trigger_type": "escalation", "org_id": "o1"})


# --- check_freshness ------------------------------------------------------------------------

@pytest.mark.parametrize(
    "status_row,now,config",
    [
        (None, datetime(2026, 1, 1, tzinfo=timezone.utc), {}),
        (
            {"overall_status": "on_track", "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc)},
            datetime(2026, 1, 1, tzinfo=timezone.utc),
            {},
        ),
        (
            {"overall_status": "at_risk", "created_at": datetime(2026, 1, 1, tzinfo=timezone.utc)},
            datetime(2026, 1, 20, tzinfo=timezone.utc),
            {},
        ),
    ],
)
def test_check_freshness_agrees_with_portfolio_staleness(status_row, now, config):
    merged = {**STALENESS_DEFAULTS, **config}
    expected_bucket, expected_meta = classify_project_staleness(status_row, now, merged)
    is_fresh, meta = routing.check_freshness(status_row, now, config)

    assert is_fresh == (expected_bucket != "stale_no_recent_data")
    assert meta["bucket"] == expected_bucket
    for key, value in expected_meta.items():
        assert meta[key] == value


# --- resolve_conflict ------------------------------------------------------------------------

def _risk(risk_key, severity, is_new=True, risk_id="r1", customer_facing=False):
    return {
        "id": risk_id, "risk_key": risk_key, "severity": severity, "is_new": is_new,
        "customer_facing": customer_facing,
    }


def test_resolve_conflict_on_track_plus_new_critical_risk_overrides_to_off_track():
    result = routing.resolve_conflict(
        {"status_report_id": "s1", "overall_status": "on_track"},
        [_risk("r_critical", "critical")], {},
    )
    assert result["conflict_detected"] is True
    assert result["resolved_status"] == "off_track"
    assert result["raw_status"] == "on_track"
    assert result["based_on"] == {"status_report_id": "s1", "risk_ids": ["r1"]}
    assert "r_critical" in result["resolution_reason"]


def test_resolve_conflict_on_track_plus_new_high_risk_overrides_to_at_risk():
    result = routing.resolve_conflict(
        {"status_report_id": "s1", "overall_status": "on_track"},
        [_risk("r_high", "high")], {},
    )
    assert result["conflict_detected"] is True
    assert result["resolved_status"] == "at_risk"


def test_resolve_conflict_off_track_plus_new_high_risk_no_conflict_already_above_floor():
    result = routing.resolve_conflict(
        {"status_report_id": "s1", "overall_status": "off_track"},
        [_risk("r_high", "high")], {},
    )
    assert result["conflict_detected"] is False
    assert result["resolved_status"] == "off_track"
    assert result["resolution_reason"] is None


def test_resolve_conflict_non_new_high_severity_risk_does_not_trigger():
    result = routing.resolve_conflict(
        {"status_report_id": "s1", "overall_status": "on_track"},
        [_risk("r_old", "high", is_new=False)], {},
    )
    assert result["conflict_detected"] is False
    assert result["resolved_status"] == "on_track"


def test_resolve_conflict_empty_open_risks_no_conflict():
    result = routing.resolve_conflict(
        {"status_report_id": "s1", "overall_status": "on_track"}, [], {},
    )
    assert result["conflict_detected"] is False
    assert result["based_on"]["risk_ids"] == []


def test_resolve_conflict_multiple_triggering_risks_deterministic_tie_break():
    result = routing.resolve_conflict(
        {"status_report_id": "s1", "overall_status": "on_track"},
        [_risk("r_high_b", "high", risk_id="rb"), _risk("r_critical", "critical", risk_id="rc"),
         _risk("r_high_a", "high", risk_id="ra")],
        {},
    )
    # critical outranks high regardless of key ordering
    assert "r_critical" in result["resolution_reason"]
    assert result["resolved_status"] == "off_track"
    assert set(result["based_on"]["risk_ids"]) == {"rb", "rc", "ra"}


def test_resolve_conflict_config_can_disable_overrides():
    result = routing.resolve_conflict(
        {"status_report_id": "s1", "overall_status": "on_track"},
        [_risk("r_critical", "critical")], {"override_severities": []},
    )
    assert result["conflict_detected"] is False


def test_resolve_conflict_customer_facing_low_severity_still_overrides():
    # PM-interview-calibrated: customer impact overrides severity in real triage/escalation
    # judgment -- a new, customer_facing, LOW-severity risk (well below override_severities) must
    # still trigger a conflict, landing at the default "at_risk" floor (low/medium aren't keys in
    # severity_floor, so the fallback applies).
    result = routing.resolve_conflict(
        {"status_report_id": "s1", "overall_status": "on_track"},
        [_risk("r_low_customer", "low", customer_facing=True)], {},
    )
    assert result["conflict_detected"] is True
    assert result["resolved_status"] == "at_risk"
    assert "customer-facing" in result["resolution_reason"]


def test_resolve_conflict_low_severity_non_customer_facing_does_not_override():
    result = routing.resolve_conflict(
        {"status_report_id": "s1", "overall_status": "on_track"},
        [_risk("r_low", "low", customer_facing=False)], {},
    )
    assert result["conflict_detected"] is False
