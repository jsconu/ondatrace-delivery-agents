import pytest

from pmo_agents.entitlements import EntitlementError, check_entitlement, grant_entitlement
from scripts.enforce_legacy_billing_grace_period import enforce_grace_period
from scripts.migrate_legacy_orgs_billing import migrate_legacy_orgs


def _migrated_ids(migrated: list[dict]) -> set[str]:
    """The real test database can carry unrelated pre-existing orgs (this function runs against
    the WHOLE database by design, in production) -- tests filter to just their own org_id rather
    than assume total isolation across the whole database."""
    return {str(row["id"]) for row in migrated}


def test_migrate_sets_grace_period_only_for_orgs_with_enabled_entitlements_and_no_customer(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")

    migrated = migrate_legacy_orgs(pg_conn, grace_period_days=30)

    assert org_id in _migrated_ids(migrated)
    row = pg_conn.execute(
        "SELECT legacy_grace_period_ends_at FROM orgs WHERE id = %s", (org_id,)
    ).fetchone()
    assert row["legacy_grace_period_ends_at"] is not None


def test_migrate_skips_orgs_with_no_enabled_entitlements(pg_conn, org_id):
    migrated = migrate_legacy_orgs(pg_conn, grace_period_days=30)
    assert org_id not in _migrated_ids(migrated)


def test_migrate_skips_orgs_that_already_have_a_stripe_customer(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    pg_conn.execute("UPDATE orgs SET stripe_customer_id = 'cus_already_billed' WHERE id = %s", (org_id,))

    migrated = migrate_legacy_orgs(pg_conn, grace_period_days=30)
    assert org_id not in _migrated_ids(migrated)


def test_migrate_is_safe_to_rerun_without_resetting_grace_period(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    migrate_legacy_orgs(pg_conn, grace_period_days=30)
    first_deadline = pg_conn.execute(
        "SELECT legacy_grace_period_ends_at FROM orgs WHERE id = %s", (org_id,)
    ).fetchone()["legacy_grace_period_ends_at"]

    migrate_legacy_orgs(pg_conn, grace_period_days=99)  # a re-run with a different arg
    second_deadline = pg_conn.execute(
        "SELECT legacy_grace_period_ends_at FROM orgs WHERE id = %s", (org_id,)
    ).fetchone()["legacy_grace_period_ends_at"]

    assert first_deadline == second_deadline  # unaffected -- already-set grace periods aren't reset


def test_enforce_revokes_entitlements_for_orgs_past_their_grace_period(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    grant_entitlement(pg_conn, org_id, "risk")
    pg_conn.execute(
        "UPDATE orgs SET legacy_grace_period_ends_at = now() - interval '1 day' WHERE id = %s",
        (org_id,),
    )

    results = enforce_grace_period(pg_conn)

    result_for_org = next(r for r in results if r["org_id"] == org_id)
    assert result_for_org["revoked_count"] == 2
    with pytest.raises(EntitlementError):
        check_entitlement(pg_conn, org_id, "status")
    with pytest.raises(EntitlementError):
        check_entitlement(pg_conn, org_id, "risk")


def test_enforce_does_not_touch_orgs_still_within_their_grace_period(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    pg_conn.execute(
        "UPDATE orgs SET legacy_grace_period_ends_at = now() + interval '10 days' WHERE id = %s",
        (org_id,),
    )

    results = enforce_grace_period(pg_conn)

    assert org_id not in {r["org_id"] for r in results}
    entitlement = check_entitlement(pg_conn, org_id, "status")
    assert entitlement.enabled is True


def test_enforce_does_not_touch_orgs_that_completed_billing_setup(pg_conn, org_id):
    grant_entitlement(pg_conn, org_id, "status")
    pg_conn.execute(
        "UPDATE orgs SET legacy_grace_period_ends_at = now() - interval '1 day', "
        "stripe_customer_id = 'cus_completed_setup' WHERE id = %s",
        (org_id,),
    )

    results = enforce_grace_period(pg_conn)

    assert org_id not in {r["org_id"] for r in results}
    entitlement = check_entitlement(pg_conn, org_id, "status")
    assert entitlement.enabled is True
