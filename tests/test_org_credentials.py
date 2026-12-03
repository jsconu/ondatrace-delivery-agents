"""connectors.org_credentials: renewing an organization source's sign-in (Jira, Salesforce, Teams)."""

from datetime import datetime, timedelta, timezone

from pmo_agents.connectors import org_credentials as oc
from pmo_agents.connectors.tools import create_org_connector, fetch_connector_row

SOON = timedelta(minutes=5)


def _source(conn, org_id, credentials, config=None):
    return create_org_connector(conn, org_id, None, "jira_cloud_site", "site", config=config or {},
                                credentials=credentials, enabled=True)


def _expires(minutes):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def test_renewal_keeps_the_rotated_refresh_token(pg_conn, org_id):
    cid = _source(pg_conn, org_id, {"access_token": "a1", "refresh_token": "r1", "expires_at": _expires(1)})
    seen = []
    renewed = oc.renew(pg_conn, org_id, cid, lambda c: seen.append(c["refresh_token"]) or
                       {"access_token": "a2", "refresh_token": "r2", "expires_at": _expires(60)},
                       needed=lambda c: oc.expiring(c, SOON))
    assert seen == ["r1"] and renewed["refresh_token"] == "r2"
    assert fetch_connector_row(pg_conn, org_id, cid)["credentials"]["refresh_token"] == "r2"


def test_a_token_another_sync_just_renewed_is_not_renewed_again(pg_conn, org_id):
    cid = _source(pg_conn, org_id, {"access_token": "theirs", "refresh_token": "r2", "expires_at": _expires(60)})
    calls = []
    current = oc.renew(pg_conn, org_id, cid, lambda c: calls.append(1) or {}, needed=lambda c: oc.expiring(c, SOON))
    assert current["access_token"] == "theirs" and calls == []


def test_sites_sharing_one_sign_in_are_renewed_together(pg_conn, org_id):
    shared = {"access_token": "a1", "refresh_token": "r1", "expires_at": _expires(1)}
    first = _source(pg_conn, org_id, shared, {"sign_in_id": "s-1"})
    second = _source(pg_conn, org_id, {**shared, "cloud_id": "other"}, {"sign_in_id": "s-1"})
    other = _source(pg_conn, org_id, shared, {"sign_in_id": "s-2"})
    oc.renew(pg_conn, org_id, first, lambda c: {"access_token": "a2", "refresh_token": "r2"},
             needed=lambda c: True, shared_by="sign_in_id")
    creds = {cid: fetch_connector_row(pg_conn, org_id, cid)["credentials"] for cid in (first, second, other)}
    assert creds[first]["refresh_token"] == creds[second]["refresh_token"] == "r2"
    assert creds[second]["cloud_id"] == "other" and creds[other]["refresh_token"] == "r1"


def test_unknown_expiry_counts_as_expiring():
    assert oc.expiring({}, SOON) and oc.expiring({"expires_at": "not a date"}, SOON)
    assert not oc.expiring({"expires_at": _expires(60)}, SOON)
