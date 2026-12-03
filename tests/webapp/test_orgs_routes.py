from webapp import queries
from webapp.auth import hash_password
from webapp.terms import TERMS_VERSION


def _add_second_org(pg_conn, user_id: str, is_owner: bool = False) -> str:
    """Gives a user a SECOND org membership -- needed to exercise the picker page at all now that
    a single-org account (the normal case) never sees it, per list_orgs_view's own single-org
    redirect."""
    row = pg_conn.execute(
        "INSERT INTO orgs (name, is_pilot, billing_exempt) VALUES ('Second Org', true, true) RETURNING id"
    ).fetchone()
    second_org_id = str(row["id"])
    pg_conn.execute(
        "INSERT INTO user_orgs (user_id, org_id, is_owner) VALUES (%s, %s, %s)",
        (user_id, second_org_id, is_owner),
    )
    return second_org_id


def test_a_single_org_account_is_redirected_straight_to_today(client, org_id):
    """The normal case, per the confirmed "get rid of the picker page" decision -- every account
    with exactly one org (self-service signup always creates exactly one; the Members page can no
    longer add an existing account to a second one) lands on Today with zero picker in between."""
    resp = client.get("/orgs", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/today"


def test_a_zero_org_account_still_sees_the_picker(anon_client, pg_conn):
    """The genuinely rare edge case -- a freshly CLI-created account with no org yet -- still gets
    a real page rather than a redirect with nowhere to go."""
    user = queries.create_user(pg_conn, "zero-org@example.com", hash_password("pw1234567"), [])
    pg_conn.execute(
        "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)",
        (user["user_id"], TERMS_VERSION),
    )
    queries.set_user_role(pg_conn, user["user_id"], "skipped")  # skip the role-onboarding detour

    anon_client.post("/login", data={"email": "zero-org@example.com", "password": "pw1234567"})
    resp = anon_client.get("/orgs")
    assert resp.status_code == 200
    assert "No orgs exist yet." in resp.text


def test_a_two_org_account_still_sees_the_picker(client, pg_conn, org_id, test_user):
    _add_second_org(pg_conn, test_user["id"])
    resp = client.get("/orgs")
    assert resp.status_code == 200
    assert org_id in resp.text


def test_org_picker_shows_billing_and_members_links_only_for_an_owner(client, pg_conn, org_id, test_user):
    """test_user is an Owner by default (Phase 56) -- the picker shows the Owner-only links. A
    second org is added purely so the picker actually renders at all (a single-org account now
    redirects straight past it)."""
    _add_second_org(pg_conn, test_user["id"])
    resp = client.get("/orgs")
    assert resp.status_code == 200
    assert f"/orgs/{org_id}/billing/manage-agents" in resp.text
    assert f"/orgs/{org_id}/members" in resp.text


def test_org_picker_hides_billing_and_members_links_for_a_plain_member(member_client, pg_conn, org_id, member_user):
    _add_second_org(pg_conn, member_user["id"])
    resp = member_client.get("/orgs")
    assert resp.status_code == 200
    assert f"/orgs/{org_id}/billing/manage-agents" not in resp.text
    assert f"/orgs/{org_id}/members" not in resp.text
