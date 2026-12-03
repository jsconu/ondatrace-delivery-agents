"""Mocked persistence tests. Database integration and concurrency tests remain P0."""
from unittest.mock import Mock

from pmo_agents.billing.lite_policy import LiteCapability
from pmo_agents.billing.lite_store import account_plan, check_lite_write, create_lite_plan


def _conn(*rows):
    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = rows
    return conn


def test_unprovisioned_existing_org_is_not_assumed_lite():
    assert account_plan(_conn(None), "org") is None


def test_reject_lite_for_existing_stripe_customer():
    conn = _conn({"stripe_customer_id": "cus_123", "stripe_subscription_id": None, "billing_exempt": False})
    assert not create_lite_plan(conn, "org")
    assert conn.execute.call_count == 1


def test_reject_lite_for_operator_billing_exemption():
    conn = _conn({"stripe_customer_id": None, "stripe_subscription_id": None, "billing_exempt": True})
    assert not create_lite_plan(conn, "org")


def test_create_explicit_lite_state_once_only():
    conn = _conn(
        {"stripe_customer_id": None, "stripe_subscription_id": None, "billing_exempt": False},
        {"org_id": "org"},
    )
    assert create_lite_plan(conn, "org")


def test_lite_project_cap_checks_database_counts():
    conn = _conn({"id": "org"}, {"plan": "free_individual"}, {"n": 1})
    result = check_lite_write(conn, "org", LiteCapability.CREATE_PROJECT)
    assert result is not None and not result.allowed and result.upgrade_required


def test_lite_private_evidence_monthly_cap():
    conn = _conn({"id": "org"}, {"plan": "free_individual"}, {"n": 100})
    result = check_lite_write(conn, "org", LiteCapability.PRIVATE_EVIDENCE)
    assert result is not None and not result.allowed and result.upgrade_required


def test_lite_private_evidence_under_cap():
    conn = _conn({"id": "org"}, {"plan": "free_individual"}, {"n": 99})
    result = check_lite_write(conn, "org", LiteCapability.PRIVATE_EVIDENCE)
    assert result is not None and result.allowed


def test_existing_nonlite_org_is_untouched():
    conn = _conn({"id": "org"}, None)
    assert check_lite_write(conn, "org", LiteCapability.CREATE_PROJECT) is None
