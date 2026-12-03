"""Tests for the per-org worker settings added in migration 052 and the operator commands that
change them (webapp/queries/orgs.py)."""

import pytest

from webapp import queries


def _org(conn, org_id, column):
    return conn.execute(f"SELECT {column} AS v FROM orgs WHERE id = %s", (org_id,)).fetchone()["v"]


def test_a_new_org_defaults_to_utc_with_automation_on(pg_conn):
    org_id = queries.create_org(pg_conn, "Fresh Org")

    assert (_org(pg_conn, org_id, "timezone"), _org(pg_conn, org_id, "automation_enabled")) == ("UTC", True)


def test_set_org_timezone_stores_a_valid_iana_name(pg_conn, org_id):
    queries.set_org_timezone(pg_conn, org_id, "America/Denver")

    assert _org(pg_conn, org_id, "timezone") == "America/Denver"


@pytest.mark.parametrize("bad", ["Mars/Olympus_Mons", "", "../etc/passwd", "Denver"])
def test_set_org_timezone_rejects_an_unknown_name_with_a_helpful_message(pg_conn, org_id, bad):
    with pytest.raises(ValueError, match="IANA"):
        queries.set_org_timezone(pg_conn, org_id, bad)

    assert _org(pg_conn, org_id, "timezone") == "UTC"


def test_set_org_automation_toggles_the_switch(pg_conn, org_id):
    queries.set_org_automation(pg_conn, org_id, False)
    assert _org(pg_conn, org_id, "automation_enabled") is False

    queries.set_org_automation(pg_conn, org_id, True)
    assert _org(pg_conn, org_id, "automation_enabled") is True


def test_the_setters_fail_loudly_for_an_org_that_does_not_exist(pg_conn):
    missing = "00000000-0000-0000-0000-000000000000"

    with pytest.raises(ValueError, match="no org found"):
        queries.set_org_timezone(pg_conn, missing, "UTC")
    with pytest.raises(ValueError, match="no org found"):
        queries.set_org_automation(pg_conn, missing, True)
