import pytest

from pmo_agents.entitlements import (
    EntitlementError,
    check_entitlement,
    grant_entitlement,
    require_entitlement,
    revoke_entitlement,
)


def test_missing_row_raises(pg_conn, org_id):
    with pytest.raises(EntitlementError):
        check_entitlement(pg_conn, org_id, "intake")


def test_disabled_row_raises(pg_conn, org_id):
    pg_conn.execute(
        "INSERT INTO org_entitlements (org_id, agent_name, enabled) VALUES (%s, 'intake', false)",
        (org_id,),
    )
    with pytest.raises(EntitlementError):
        check_entitlement(pg_conn, org_id, "intake")


def test_enabled_row_returns_entitlement(pg_conn, entitled_org_id):
    entitlement = check_entitlement(pg_conn, entitled_org_id, "intake")
    assert entitlement.enabled is True
    assert entitlement.tier == "standard"


def test_decorator_blocks_unentitled_call(pg_conn, org_id):
    @require_entitlement("intake")
    def dummy_agent_entry(conn, org_id, entitlement=None):
        return "should not reach here"

    with pytest.raises(EntitlementError):
        dummy_agent_entry(pg_conn, org_id)


def test_decorator_allows_entitled_call(pg_conn, entitled_org_id):
    @require_entitlement("intake")
    def dummy_agent_entry(conn, org_id, entitlement=None):
        return entitlement.tier

    assert dummy_agent_entry(pg_conn, entitled_org_id) == "standard"


def test_revoke_entitlement_disables_a_missing_row(pg_conn, org_id):
    revoke_entitlement(pg_conn, org_id, "intake")
    with pytest.raises(EntitlementError):
        check_entitlement(pg_conn, org_id, "intake")


def test_revoke_entitlement_disables_an_enabled_row(pg_conn, entitled_org_id):
    revoke_entitlement(pg_conn, entitled_org_id, "intake")
    with pytest.raises(EntitlementError):
        check_entitlement(pg_conn, entitled_org_id, "intake")


def test_revoke_entitlement_is_idempotent_on_already_disabled_row(pg_conn, org_id):
    revoke_entitlement(pg_conn, org_id, "intake")
    revoke_entitlement(pg_conn, org_id, "intake")  # no error on a second call
    with pytest.raises(EntitlementError):
        check_entitlement(pg_conn, org_id, "intake")


def test_grant_after_revoke_re_enables(pg_conn, org_id):
    revoke_entitlement(pg_conn, org_id, "intake")
    grant_entitlement(pg_conn, org_id, "intake")
    entitlement = check_entitlement(pg_conn, org_id, "intake")
    assert entitlement.enabled is True
