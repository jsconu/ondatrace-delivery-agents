"""Direct, plain-call tests for webapp/org_access.py -- an architecture-review deepening
(2026-09-15) that split these two concerns out of webapp/auth.py::require_org_access so they're
testable with a one-line call instead of a full HTTP round trip through TestClient."""

from datetime import datetime, timedelta, timezone

from tests.fixtures.portfolio_fixtures import seed_project
from webapp.org_access import BillingRequiredError, check_billing_gate, compute_header_context

import pytest


def _make_org_needing_billing(pg_conn, org_id: str) -> None:
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt = false, stripe_customer_id = NULL, legacy_grace_period_ends_at = NULL "
        "WHERE id = %s",
        (org_id,),
    )


class TestCheckBillingGate:
    def test_a_billing_exempt_org_is_always_clear(self, pg_conn, org_id):
        # org_id fixture already seeds billing_exempt=true.
        assert check_billing_gate(pg_conn, org_id, "/orgs/x/today", is_operator=False) is None

    def test_an_org_with_a_stripe_customer_is_clear(self, pg_conn, org_id):
        pg_conn.execute("UPDATE orgs SET billing_exempt = false, stripe_customer_id = 'cus_x' WHERE id = %s", (org_id,))
        assert check_billing_gate(pg_conn, org_id, "/orgs/x/today", is_operator=False) is None

    def test_an_org_needing_billing_with_no_grace_period_raises(self, pg_conn, org_id):
        _make_org_needing_billing(pg_conn, org_id)
        with pytest.raises(BillingRequiredError) as exc_info:
            check_billing_gate(pg_conn, org_id, "/orgs/x/today", is_operator=False)
        assert exc_info.value.org_id == org_id

    def test_the_billing_path_itself_is_exempt(self, pg_conn, org_id):
        _make_org_needing_billing(pg_conn, org_id)
        result = check_billing_gate(pg_conn, org_id, f"/orgs/{org_id}/billing/setup", is_operator=False)
        assert result is None

    def test_a_site_operator_is_exempt(self, pg_conn, org_id):
        _make_org_needing_billing(pg_conn, org_id)
        result = check_billing_gate(pg_conn, org_id, "/orgs/x/today", is_operator=True)
        assert result is None

    def test_within_an_active_grace_period_returns_a_warning_instead_of_raising(self, pg_conn, org_id):
        _make_org_needing_billing(pg_conn, org_id)
        grace_end = datetime.now(timezone.utc) + timedelta(days=5)
        pg_conn.execute(
            "UPDATE orgs SET legacy_grace_period_ends_at = %s WHERE id = %s", (grace_end, org_id)
        )
        result = check_billing_gate(pg_conn, org_id, "/orgs/x/today", is_operator=False)
        assert result == {"org_id": org_id, "grace_period_ends_at": grace_end}

    def test_activated_lite_bypasses_billing_without_stripe(self, pg_conn, org_id):
        from pmo_agents.billing.lite_store import create_lite_plan
        _make_org_needing_billing(pg_conn, org_id)
        assert create_lite_plan(pg_conn, org_id)
        assert check_billing_gate(pg_conn, org_id, f"/orgs/{org_id}/today", False) is None

    def test_unactivated_lite_start_route_only_is_accessible(self, pg_conn, org_id):
        _make_org_needing_billing(pg_conn, org_id)
        assert check_billing_gate(pg_conn, org_id, f"/orgs/{org_id}/lite/start", False) is None
        with pytest.raises(BillingRequiredError):
            check_billing_gate(pg_conn, org_id, f"/orgs/{org_id}/today", False)

    def test_an_expired_grace_period_raises(self, pg_conn, org_id):
        _make_org_needing_billing(pg_conn, org_id)
        grace_end = datetime.now(timezone.utc) - timedelta(days=1)
        pg_conn.execute(
            "UPDATE orgs SET legacy_grace_period_ends_at = %s WHERE id = %s", (grace_end, org_id)
        )
        with pytest.raises(BillingRequiredError):
            check_billing_gate(pg_conn, org_id, "/orgs/x/today", is_operator=False)


class TestComputeHeaderContext:
    def test_no_access_returns_a_null_context_with_zero_queries_needed(self, pg_conn):
        # A bogus org_id would fail any real query -- proves this genuinely short-circuits.
        result = compute_header_context(pg_conn, "00000000-0000-0000-0000-000000000000", can_access_projects=False)
        assert result == {"header_skyline": None, "header_skyline_overflow": 0}

    def test_with_access_and_no_finalized_projects_returns_an_empty_skyline(self, pg_conn, org_id):
        result = compute_header_context(pg_conn, org_id, can_access_projects=True)
        assert result["header_skyline"]["buildings"] == []
        assert result["header_skyline_overflow"] == 0

    def test_with_access_and_finalized_projects_returns_a_real_skyline(self, pg_conn, org_id):
        seed_project(pg_conn, org_id, "Alpha")
        seed_project(pg_conn, org_id, "Beta", status="draft")  # not finalized -- must be excluded

        result = compute_header_context(pg_conn, org_id, can_access_projects=True)

        assert len(result["header_skyline"]["buildings"]) == 1
        assert result["header_skyline"]["buildings"][0]["name"] == "Alpha"
        assert result["header_skyline_overflow"] == 0
