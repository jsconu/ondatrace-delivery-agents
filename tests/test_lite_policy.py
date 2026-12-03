"""Pure Lite policy specification tests (no production signup enabled)."""
from pmo_agents.billing.lite_policy import (
    AccountPlan, LiteCapability, LiteLimits, evaluate_lite_action,
)


def test_lite_plan_distinct_from_paid_and_billing_exemption():
    assert AccountPlan.LITE.value == "free_individual"
    assert AccountPlan.TEAM.value == "team"
    assert AccountPlan.LITE.value != "billing_exempt"


def test_first_project_and_private_note_allowed():
    assert evaluate_lite_action(LiteCapability.CREATE_PROJECT, active_projects=0).allowed
    assert evaluate_lite_action(LiteCapability.PRIVATE_EVIDENCE, private_evidence_this_month=0).allowed


def test_second_project_and_second_seat_need_upgrade():
    p = evaluate_lite_action(LiteCapability.CREATE_PROJECT, active_projects=1)
    s = evaluate_lite_action(LiteCapability.INVITE_MEMBER, members=1)
    assert not p.allowed and p.upgrade_required
    assert not s.allowed and s.upgrade_required


def test_private_note_quota_is_bounded():
    assert evaluate_lite_action(LiteCapability.PRIVATE_EVIDENCE, private_evidence_this_month=99).allowed
    assert not evaluate_lite_action(LiteCapability.PRIVATE_EVIDENCE, private_evidence_this_month=100).allowed


def test_paid_features_are_not_silently_unlocked():
    for action in (
        LiteCapability.BACKGROUND_MONITORING, LiteCapability.SHARED_EVIDENCE,
        LiteCapability.SOURCE_WRITEBACK,
    ):
        decision = evaluate_lite_action(action)
        assert not decision.allowed and decision.upgrade_required


def test_invalid_usage_fails_closed():
    assert not evaluate_lite_action(LiteCapability.PRIVATE_EVIDENCE, private_evidence_this_month=-1).allowed


def test_limits_can_be_policy_configured_without_stripe_prices():
    limits = LiteLimits(max_active_projects=2, max_private_evidence_per_month=5)
    assert evaluate_lite_action(LiteCapability.CREATE_PROJECT, active_projects=1, limits=limits).allowed
    assert not evaluate_lite_action(LiteCapability.PRIVATE_EVIDENCE, private_evidence_this_month=5, limits=limits).allowed
