from pmo_agents.action_policy import ActionDisposition, ActionKind, decide_action


def test_recording_evidence_is_safe_to_auto_execute():
    decision = decide_action(ActionKind.RECORD_EVIDENCE)
    assert decision.disposition == ActionDisposition.AUTO_EXECUTE
    assert decision.may_execute is True


def test_autonomous_native_task_update_can_execute():
    decision = decide_action(
        ActionKind.TASK_UPDATE, operating_mode="autonomous", customer_facing=False
    )
    assert decision.disposition == ActionDisposition.AUTO_EXECUTE


def test_coaching_task_update_requires_review():
    decision = decide_action(
        ActionKind.TASK_UPDATE, operating_mode="coaching", customer_facing=False
    )
    assert decision.disposition == ActionDisposition.REQUIRE_REVIEW


def test_customer_facing_task_update_requires_review_even_in_autonomous_mode():
    decision = decide_action(
        ActionKind.TASK_UPDATE, operating_mode="autonomous", customer_facing=True
    )
    assert decision.disposition == ActionDisposition.REQUIRE_REVIEW


def test_committed_milestone_and_external_comms_always_require_review():
    assert (
        decide_action(ActionKind.COMMITTED_MILESTONE_CHANGE).disposition
        == ActionDisposition.REQUIRE_REVIEW
    )
    assert (
        decide_action(ActionKind.EXTERNAL_COMMUNICATION).disposition
        == ActionDisposition.REQUIRE_REVIEW
    )


def test_detector_absence_never_grants_automatic_risk_closure():
    without_evidence = decide_action(ActionKind.CLOSE_RISK, has_resolution_evidence=False)
    with_evidence = decide_action(ActionKind.CLOSE_RISK, has_resolution_evidence=True)
    assert without_evidence.disposition == ActionDisposition.REQUIRE_REVIEW
    assert with_evidence.disposition == ActionDisposition.REQUIRE_REVIEW
