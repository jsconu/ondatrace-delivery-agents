from pmo_agents.orchestrator_agent.activity_summary import bot_label, summarize_event


def test_dispatched_status_check_summary():
    assert summarize_event("scheduled_cycle_status", {"agent_name": "status", "outcome": "dispatched"}) == "Status check completed."


def test_skipped_not_entitled_summary():
    result = summarize_event("scheduled_cycle_risk", {"agent_name": "risk", "outcome": "skipped_not_entitled"})
    assert result == "Risk scan skipped — not entitled."


def test_failed_summary_includes_detail():
    result = summarize_event(
        "scheduled_cycle_comms", {"agent_name": "comms", "outcome": "failed", "detail": "timeout"}
    )
    assert result == "Comms draft failed: timeout."


def test_unknown_agent_name_falls_back_to_a_readable_label():
    result = summarize_event("status_query", {"agent_name": "some_new_agent", "outcome": "dispatched"})
    assert result == "Some new agent completed."


def test_conflict_check_with_conflict_detected():
    result = summarize_event("conflict_check", {"conflict_detected": True, "resolved_status": "off_track"})
    assert result == "Conflict detected between Status and Risk — status escalated to off_track."


def test_conflict_check_without_conflict():
    result = summarize_event("conflict_check", {"conflict_detected": False})
    assert result == "Status and Risk agreed — no conflict this cycle."


def test_portfolio_freshness_flag():
    result = summarize_event("portfolio_freshness_flag", {"bucket": "stale_no_recent_data"})
    assert result == "Portfolio freshness check flagged a project as stale_no_recent_data."


def test_comms_missing_data():
    result = summarize_event("comms_missing_data", {"reason": "zero records resolved"})
    assert result == "Comms draft skipped — zero records resolved."


def test_connector_unmapped_status():
    result = summarize_event("connector_unmapped_status", {"unmapped_statuses": ["Weird Status"]})
    assert result == "Connector sync saw an unrecognized status value: Weird Status."


def test_handoff_stub():
    result = summarize_event("handoff_stub", {"target_agent": "status"})
    assert result == "Charter finalized — handoff to status isn't wired up yet."


def test_escalation_event_types():
    for event_type in ("portfolio_escalation", "risk_escalation", "status_escalation"):
        result = summarize_event(event_type, {"reason": "off track for 2 cycles"})
        assert result == "Escalation flagged: off track for 2 cycles."


def test_unknown_event_type_falls_back_to_a_readable_generic_sentence():
    result = summarize_event("some_future_event_type", {})
    assert result == "Some future event type."


def test_none_routing_decision_does_not_raise():
    assert summarize_event("some_future_event_type", None) == "Some future event type."


def test_bot_label_for_dispatch_event_types_reads_the_real_agent_name():
    assert bot_label("scheduled_cycle_status", {"agent_name": "status"}) == "Status check"
    assert bot_label("scheduled_cycle_risk", {"agent_name": "risk"}) == "Risk scan"
    assert bot_label("new_project_intake", {"agent_name": "intake"}) == "Intake turn"


def test_bot_label_for_comms_events():
    assert bot_label("comms_missing_data", {}) == "Comms draft"
    assert bot_label("status_query_comms", {"agent_name": "comms"}) == "Comms draft"


def test_bot_label_for_escalation_events():
    assert bot_label("portfolio_escalation", {}) == "Portfolio rollup"
    assert bot_label("risk_escalation", {}) == "Risk scan"
    assert bot_label("status_escalation", {}) == "Status check"


def test_bot_label_for_handoff_stub_is_intake():
    assert bot_label("handoff_stub", {}) == "Intake turn"


def test_bot_label_for_connector_unmapped_status_is_its_own_label():
    assert bot_label("connector_unmapped_status", {}) == "Connector sync"


def test_bot_label_for_orchestrator_owned_events():
    assert bot_label("conflict_check", {}) == "Orchestrator"
    assert bot_label("portfolio_freshness_flag", {}) == "Orchestrator"


def test_bot_label_falls_back_to_orchestrator_for_unknown_event_types():
    assert bot_label("some_future_event_type", {}) == "Orchestrator"
