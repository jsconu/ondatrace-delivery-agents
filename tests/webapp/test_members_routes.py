from urllib.parse import unquote
import re

import psycopg
import pytest

from webapp import queries as webapp_queries
from webapp.auth import hash_password


def test_members_list_renders_owner_and_member_with_correct_badges(client, pg_conn, org_id, test_user):
    webapp_queries.create_user(pg_conn, "bob@example.com", hash_password("pw"), [org_id])

    resp = client.get(f"/orgs/{org_id}/members")
    assert resp.status_code == 200
    assert test_user["email"] in resp.text
    assert "bob@example.com" in resp.text
    assert ">Owner<" in resp.text
    assert ">Member<" in resp.text


def test_add_existing_user_succeeds(client, pg_conn, org_id):
    webapp_queries.create_user(pg_conn, "carol@example.com", hash_password("pw"), [])
    resp = client.post(f"/orgs/{org_id}/members/add", data={"email": "carol@example.com"}, follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == f"/orgs/{org_id}/members"

    follow = client.get(f"/orgs/{org_id}/members")
    assert "carol@example.com" in follow.text


def test_add_a_user_already_in_a_different_org_fails_with_a_clear_error(client, pg_conn, org_id):
    other_org_row = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other Org') RETURNING id").fetchone()
    webapp_queries.create_user(pg_conn, "dave@example.com", hash_password("pw"), [str(other_org_row["id"])])

    resp = client.post(f"/orgs/{org_id}/members/add", data={"email": "dave@example.com"}, follow_redirects=False)
    assert resp.status_code == 303
    assert "already belongs to a different organization" in unquote(resp.headers["location"])

    members = client.get(f"/orgs/{org_id}/members")
    assert "dave@example.com" not in members.text


def test_re_adding_an_existing_member_of_the_same_org_is_a_safe_no_op(client, pg_conn, org_id):
    webapp_queries.create_user(pg_conn, "erin@example.com", hash_password("pw"), [org_id])

    resp = client.post(f"/orgs/{org_id}/members/add", data={"email": "erin@example.com"}, follow_redirects=False)
    assert resp.status_code == 303
    assert "error=" not in resp.headers["location"]


def test_add_unknown_email_fails_with_a_clear_error(client, org_id):
    resp = client.post(
        f"/orgs/{org_id}/members/add", data={"email": "nobody@example.com"}, follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]

    follow = client.get(resp.headers["location"])
    assert "no user found" in follow.text.lower()


def test_remove_a_plain_member_succeeds(client, pg_conn, org_id):
    user = webapp_queries.create_user(pg_conn, "dave@example.com", hash_password("pw"), [org_id])
    resp = client.post(f"/orgs/{org_id}/members/{user['user_id']}/remove", follow_redirects=False)
    assert resp.status_code == 303
    assert "error=" not in resp.headers["location"]

    row = pg_conn.execute(
        "SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user["user_id"])
    ).fetchone()
    assert row is None


def test_cannot_remove_the_only_owner(client, org_id, test_user):
    resp = client.post(f"/orgs/{org_id}/members/{test_user['id']}/remove", follow_redirects=False)
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]

    row = client.get(f"/orgs/{org_id}/members")
    assert test_user["email"] in row.text  # still there


def test_promote_then_demote_works_once_a_second_owner_exists(client, pg_conn, org_id, test_user):
    user = webapp_queries.create_user(pg_conn, "erin@example.com", hash_password("pw"), [org_id])

    promote_resp = client.post(f"/orgs/{org_id}/members/{user['user_id']}/promote", follow_redirects=False)
    assert promote_resp.status_code == 303
    assert "error=" not in promote_resp.headers["location"]
    row = pg_conn.execute(
        "SELECT is_owner FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, user["user_id"])
    ).fetchone()
    assert row["is_owner"] is True

    # Now two Owners exist -- demoting the original test_user must succeed.
    demote_resp = client.post(f"/orgs/{org_id}/members/{test_user['id']}/demote", follow_redirects=False)
    assert demote_resp.status_code == 303
    assert "error=" not in demote_resp.headers["location"]
    row = pg_conn.execute(
        "SELECT is_owner FROM user_orgs WHERE org_id = %s AND user_id = %s", (org_id, test_user["id"])
    ).fetchone()
    assert row["is_owner"] is False


def test_cannot_demote_the_only_owner(client, org_id, test_user):
    resp = client.post(f"/orgs/{org_id}/members/{test_user['id']}/demote", follow_redirects=False)
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]


def test_update_area_access_toggles_persist(client, pg_conn, org_id):
    user = webapp_queries.create_user(pg_conn, "frank@example.com", hash_password("pw"), [org_id])

    resp = client.post(
        f"/orgs/{org_id}/members/{user['user_id']}/access",
        data={"can_access_portfolio": "on"},  # can_access_projects omitted -- an unchecked checkbox
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "error=" not in resp.headers["location"]

    row = pg_conn.execute(
        "SELECT can_access_portfolio, can_access_projects FROM user_orgs WHERE org_id = %s AND user_id = %s",
        (org_id, user["user_id"]),
    ).fetchone()
    assert row["can_access_portfolio"] is True
    assert row["can_access_projects"] is False


def test_a_plain_member_gets_403_on_every_members_route(member_client, org_id, member_user):
    assert member_client.get(f"/orgs/{org_id}/members").status_code == 403
    assert member_client.post(f"/orgs/{org_id}/members/add", data={"email": "x@example.com"}).status_code == 403
    assert member_client.post(f"/orgs/{org_id}/members/{member_user['id']}/remove").status_code == 403
    assert member_client.post(f"/orgs/{org_id}/members/{member_user['id']}/promote").status_code == 403
    assert member_client.post(f"/orgs/{org_id}/members/{member_user['id']}/access").status_code == 403


def test_a_site_wide_operator_can_still_reach_members_page_with_no_owner_row(client, pg_conn, org_id, test_user):
    """An operator (Phase 44) is a support/admin bypass distinct from being this org's Owner --
    proven directly by revoking test_user's own is_owner flag first. The `client` fixture injects
    `test_user` by reference (get_current_user's override closes over the same dict object), so
    mutating it here is enough -- no fresh DB fetch happens for that dict inside require_org_owner."""
    pg_conn.execute("UPDATE user_orgs SET is_owner = false WHERE org_id = %s AND user_id = %s", (org_id, test_user["id"]))
    test_user["is_operator"] = True
    resp = client.get(f"/orgs/{org_id}/members")
    assert resp.status_code == 200


def test_portfolio_toggle_blocks_a_restricted_member(member_client, pg_conn, org_id, member_user):
    pg_conn.execute(
        "UPDATE user_orgs SET can_access_portfolio = false WHERE org_id = %s AND user_id = %s",
        (org_id, member_user["id"]),
    )
    assert member_client.get(f"/orgs/{org_id}/portfolio").status_code == 403
    # Projects is untouched -- the two toggles are independent.
    assert member_client.get(f"/orgs/{org_id}/projects").status_code == 200


def test_projects_toggle_blocks_a_restricted_member(member_client, pg_conn, org_id, member_user):
    from pmo_agents.entitlements import grant_entitlement
    grant_entitlement(pg_conn, org_id, "industry_watch")
    pg_conn.execute(
        "UPDATE user_orgs SET can_access_projects = false WHERE org_id = %s AND user_id = %s",
        (org_id, member_user["id"]),
    )
    assert member_client.get(f"/orgs/{org_id}/projects").status_code == 403
    assert member_client.get(f"/orgs/{org_id}/portfolio").status_code == 200
    # Industry watch names projects and what's happening to them, so it follows the Projects toggle.
    assert member_client.get(f"/orgs/{org_id}/industry").status_code == 403
    assert f'href="/orgs/{org_id}/industry"' not in member_client.get(f"/orgs/{org_id}/today").text


def test_unrestricted_member_can_reach_both_areas_by_default(member_client, pg_conn, org_id):
    from pmo_agents.entitlements import grant_entitlement
    grant_entitlement(pg_conn, org_id, "industry_watch")
    assert member_client.get(f"/orgs/{org_id}/portfolio").status_code == 200
    assert member_client.get(f"/orgs/{org_id}/projects").status_code == 200
    assert member_client.get(f"/orgs/{org_id}/industry").status_code == 200


def test_org_nav_shows_the_real_owner_badge_for_an_owner(client, org_id):
    resp = client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert 'badge-owner"' in resp.text
    assert 'badge-member"' not in resp.text


def test_org_nav_shows_the_real_member_badge_for_a_plain_member(member_client, org_id):
    resp = member_client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert 'badge-member' in resp.text
    assert 'badge-owner"' not in resp.text


def test_org_nav_hides_portfolio_link_for_a_portfolio_restricted_member(member_client, pg_conn, org_id, member_user):
    pg_conn.execute(
        "UPDATE user_orgs SET can_access_portfolio = false WHERE org_id = %s AND user_id = %s",
        (org_id, member_user["id"]),
    )
    resp = member_client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert f'/orgs/{org_id}/portfolio"' not in resp.text
    # Projects is untouched -- the two toggles (and their nav links) are independent.
    assert f'/orgs/{org_id}/projects"' in resp.text


def test_org_nav_hides_projects_link_for_a_projects_restricted_member(member_client, pg_conn, org_id, member_user):
    pg_conn.execute(
        "UPDATE user_orgs SET can_access_projects = false WHERE org_id = %s AND user_id = %s",
        (org_id, member_user["id"]),
    )
    resp = member_client.get(f"/orgs/{org_id}/today")
    assert resp.status_code == 200
    assert f'/orgs/{org_id}/projects"' not in resp.text
    # Portfolio is untouched -- the two toggles (and their nav links) are independent.
    assert f'/orgs/{org_id}/portfolio"' in resp.text
    assert f'/orgs/{org_id}/sources"' in resp.text


def test_org_nav_shows_portfolio_projects_and_sources_for_an_unrestricted_member(member_client, org_id):
    # Portfolio sits under Work, shown while you're in Work (five destinations, base.html).
    resp = member_client.get(f"/orgs/{org_id}/projects")
    assert resp.status_code == 200
    assert f'/orgs/{org_id}/portfolio"' in resp.text
    assert f'/orgs/{org_id}/projects"' in resp.text
    assert f'/orgs/{org_id}/sources"' in resp.text


def test_org_nav_keeps_owner_links_even_if_raw_toggles_are_off(client, pg_conn, org_id, test_user):
    """An Owner's own can_access_* columns default true and are never meant to be turned off (per
    org_members.html's own "Owners always have full access" copy), but this proves the nav
    rendering goes through the SAME owner-bypass logic require_org_access itself enforces, not a
    naive read of the raw column -- a raw false here must never hide the link for an Owner."""
    pg_conn.execute(
        "UPDATE user_orgs SET can_access_portfolio = false, can_access_projects = false "
        "WHERE org_id = %s AND user_id = %s",
        (org_id, test_user["id"]),
    )
    resp = client.get(f"/orgs/{org_id}/projects")
    assert resp.status_code == 200
    assert f'/orgs/{org_id}/portfolio"' in resp.text
    assert f'/orgs/{org_id}/projects"' in resp.text
    assert f'/orgs/{org_id}/sources"' in resp.text


def _make_org_admin(pg_conn, org_id, user_id):
    pg_conn.execute(
        "UPDATE user_orgs SET is_admin = true WHERE org_id = %s AND user_id = %s",
        (org_id, user_id),
    )


def test_owner_can_promote_and_demote_admin(client, pg_conn, org_id):
    user = webapp_queries.create_user(pg_conn, "admin@example.com", hash_password("pw"), [org_id])
    resp = client.post(f"/orgs/{org_id}/members/{user['user_id']}/promote-admin", follow_redirects=False)
    assert resp.status_code == 303
    row = pg_conn.execute(
        "SELECT is_owner, is_admin FROM user_orgs WHERE org_id = %s AND user_id = %s",
        (org_id, user["user_id"]),
    ).fetchone()
    assert row["is_owner"] is False
    assert row["is_admin"] is True

    resp = client.post(f"/orgs/{org_id}/members/{user['user_id']}/demote-admin", follow_redirects=False)
    assert resp.status_code == 303
    row = pg_conn.execute(
        "SELECT is_admin FROM user_orgs WHERE org_id = %s AND user_id = %s",
        (org_id, user["user_id"]),
    ).fetchone()
    assert row["is_admin"] is False


def test_admin_can_manage_plain_members_but_not_privileged_members(member_client, pg_conn, org_id, member_user):
    _make_org_admin(pg_conn, org_id, member_user["id"])
    # member_client begins ownerless; seed the fallback Owner before ordinary targets.
    webapp_queries.create_user(pg_conn, "seed-owner@example.com", hash_password("pw"), [org_id])
    plain = webapp_queries.create_user(pg_conn, "plain@example.com", hash_password("pw"), [org_id])
    peer = webapp_queries.create_user(pg_conn, "peer-admin@example.com", hash_password("pw"), [org_id])
    _make_org_admin(pg_conn, org_id, peer["user_id"])

    page = member_client.get(f"/orgs/{org_id}/members")
    assert page.status_code == 200
    assert ">Admin<" in page.text

    update = member_client.post(
        f"/orgs/{org_id}/members/{plain['user_id']}/access",
        data={"can_access_projects": "on"},
        follow_redirects=False,
    )
    assert update.status_code == 303
    row = pg_conn.execute(
        "SELECT can_access_portfolio, can_access_projects FROM user_orgs WHERE org_id=%s AND user_id=%s",
        (org_id, plain["user_id"]),
    ).fetchone()
    assert row["can_access_portfolio"] is False
    assert row["can_access_projects"] is True

    blocked = member_client.post(
        f"/orgs/{org_id}/members/{peer['user_id']}/remove", follow_redirects=False,
    )
    assert blocked.status_code == 303
    assert "error=" in blocked.headers["location"]
    assert pg_conn.execute(
        "SELECT 1 FROM user_orgs WHERE org_id=%s AND user_id=%s", (org_id, peer["user_id"])
    ).fetchone() is not None


def test_admin_cannot_grant_admin_or_owner_roles(member_client, pg_conn, org_id, member_user):
    _make_org_admin(pg_conn, org_id, member_user["id"])
    plain = webapp_queries.create_user(pg_conn, "role-target@example.com", hash_password("pw"), [org_id])
    assert member_client.post(
        f"/orgs/{org_id}/members/{plain['user_id']}/promote-admin"
    ).status_code == 403
    assert member_client.post(
        f"/orgs/{org_id}/members/{plain['user_id']}/promote"
    ).status_code == 403


def test_admin_nav_shows_members_but_not_owner_only_settings(member_client, pg_conn, org_id, member_user):
    _make_org_admin(pg_conn, org_id, member_user["id"])
    # Organization settings live on the Settings page (five destinations).
    resp = member_client.get(f"/orgs/{org_id}/settings")
    assert resp.status_code == 200
    assert f'/orgs/{org_id}/members"' in resp.text
    assert f'/orgs/{org_id}/automation"' not in resp.text
    assert f'/orgs/{org_id}/memory"' not in resp.text
    assert ">Admin<" in resp.text


def test_member_add_and_access_changes_are_audited(client, pg_conn, org_id, test_user):
    target = webapp_queries.create_user(pg_conn, "audit-target@example.com", hash_password("pw"), [])
    add_resp = client.post(
        f"/orgs/{org_id}/members/add",
        data={"email": "audit-target@example.com"},
        follow_redirects=False,
    )
    assert add_resp.status_code == 303

    first = pg_conn.execute(
        "SELECT * FROM org_membership_events WHERE org_id=%s ORDER BY id", (org_id,)
    ).fetchall()
    assert len(first) == 1
    assert first[0]["event_type"] == "member_added"
    assert str(first[0]["subject_user_id"]) == target["user_id"]
    assert str(first[0]["actor_user_id"]) == test_user["id"]

    access_resp = client.post(
        f"/orgs/{org_id}/members/{target['user_id']}/access",
        data={"can_access_projects": "on"},
        follow_redirects=False,
    )
    assert access_resp.status_code == 303
    last = pg_conn.execute(
        "SELECT * FROM org_membership_events WHERE org_id=%s ORDER BY id DESC LIMIT 1", (org_id,)
    ).fetchone()
    assert last["event_type"] == "area_access_changed"
    assert last["can_access_portfolio"] is False
    assert last["can_access_projects"] is True

    page = client.get(f"/orgs/{org_id}/members")
    assert "Recent access changes" in page.text
    assert "Member Added" in page.text
    assert "audit-target@example.com" in page.text


def test_readding_existing_member_does_not_create_false_added_event(client, pg_conn, org_id):
    webapp_queries.create_user(pg_conn, "already-here-audit@example.com", hash_password("pw"), [org_id])
    client.post(
        f"/orgs/{org_id}/members/add",
        data={"email": "already-here-audit@example.com"},
        follow_redirects=False,
    )
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM org_membership_events WHERE org_id=%s AND event_type='member_added'",
        (org_id,),
    ).fetchone()["n"]
    assert count == 0


def test_blocked_admin_change_does_not_write_completed_audit_event(
    member_client, pg_conn, org_id, member_user,
):
    _make_org_admin(pg_conn, org_id, member_user["id"])
    webapp_queries.create_user(pg_conn, "audit-seed-owner@example.com", hash_password("pw"), [org_id])
    peer = webapp_queries.create_user(pg_conn, "audit-peer-admin@example.com", hash_password("pw"), [org_id])
    _make_org_admin(pg_conn, org_id, peer["user_id"])

    resp = member_client.post(
        f"/orgs/{org_id}/members/{peer['user_id']}/remove",
        follow_redirects=False,
    )
    assert resp.status_code == 303
    count = pg_conn.execute(
        "SELECT count(*) AS n FROM org_membership_events WHERE org_id=%s", (org_id,)
    ).fetchone()["n"]
    assert count == 0


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE org_membership_events SET event_type='member_removed'",
        "DELETE FROM org_membership_events",
        "TRUNCATE org_membership_events",
    ],
)
def test_org_membership_audit_history_is_append_only(pg_conn, org_id, test_user, sql):
    webapp_queries.record_org_membership_event(
        pg_conn,
        org_id,
        subject_user_id=test_user["id"],
        actor_user_id=test_user["id"],
        event_type="area_access_changed",
        can_access_portfolio=True,
        can_access_projects=True,
    )
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        with pg_conn.transaction():
            pg_conn.execute(sql)
    assert pg_conn.execute(
        "SELECT count(*) AS n FROM org_membership_events WHERE org_id=%s", (org_id,)
    ).fetchone()["n"] == 1



def test_org_admin_can_invite_new_member_with_hashed_one_time_token(
    member_client, pg_conn, org_id, member_user, fake_email_sender,
):
    _make_org_admin(pg_conn, org_id, member_user["id"])
    # Preserve the org's owner invariant while this fixture acts as an Admin.
    webapp_queries.create_user(pg_conn, "invite-owner@example.com", hash_password("pw"), [org_id])

    resp = member_client.post(
        f"/orgs/{org_id}/members/invite",
        data={"email": "new-invitee@example.com"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert resp.headers["location"].startswith(f"/orgs/{org_id}/members?invite_sent=")
    assert "new-invitee" not in resp.headers["location"]   # the address never goes in the URL
    assert len(fake_email_sender.sent) == 1

    to_addresses, subject, body = fake_email_sender.sent[0]
    assert to_addresses == ["new-invitee@example.com"]
    assert "invited" in subject.lower()
    match = re.search(r"/join#token=(\S+)", body)
    assert match, body
    token = match.group(1)

    row = pg_conn.execute(
        "SELECT token_hash,accepted_at FROM org_member_invites WHERE org_id=%s AND lower(email)=lower(%s)",
        (org_id, "new-invitee@example.com"),
    ).fetchone()
    assert row is not None
    assert row["accepted_at"] is None
    assert row["token_hash"] != token
    assert len(row["token_hash"]) == 64
    assert token not in row["token_hash"]


def test_invite_acceptance_creates_plain_member_and_is_single_use(
    client, pg_conn, org_id, fake_email_sender,
):
    invite_resp = client.post(
        f"/orgs/{org_id}/members/invite",
        data={"email": "accepted-invite@example.com"},
        follow_redirects=False,
    )
    assert invite_resp.status_code == 303
    token = re.search(r"/join#token=(\S+)", fake_email_sender.sent[0][2]).group(1)

    join_page = client.get("/join")
    assert join_page.status_code == 200
    assert token not in join_page.text

    accepted = client.post(
        "/join",
        data={
            "token": token,
            "password": "long-secure-pass-123",
            "confirm_password": "long-secure-pass-123",
        },
        follow_redirects=False,
    )
    assert accepted.status_code == 303
    # Signed straight in: the link proved who they are and they just chose a password.
    assert "session_token" in accepted.headers.get("set-cookie", "")
    assert not accepted.headers["location"].startswith("/login")

    row = pg_conn.execute(
        """SELECT u.id,uo.is_owner,uo.is_admin
           FROM users u JOIN user_orgs uo ON uo.user_id=u.id
           WHERE lower(u.email)=lower(%s) AND uo.org_id=%s""",
        ("accepted-invite@example.com", org_id),
    ).fetchone()
    assert row is not None
    assert row["is_owner"] is False
    assert row["is_admin"] is False

    audit = pg_conn.execute(
        """SELECT event_type,actor_user_id,subject_user_id
           FROM org_membership_events WHERE org_id=%s ORDER BY id DESC LIMIT 1""",
        (org_id,),
    ).fetchone()
    assert audit["event_type"] == "member_added"
    assert str(audit["subject_user_id"]) == str(row["id"])

    replay = client.post(
        "/join",
        data={
            "token": token,
            "password": "another-secure-pass-123",
            "confirm_password": "another-secure-pass-123",
        },
        follow_redirects=False,
    )
    assert replay.status_code == 400
    assert "invalid or has expired" in replay.text.lower()


def test_invite_rejects_existing_account_and_sends_no_invite(
    client, pg_conn, org_id, fake_email_sender,
):
    webapp_queries.create_user(pg_conn, "already-here@example.com", hash_password("pw"), [])
    before = len(fake_email_sender.sent)
    resp = client.post(
        f"/orgs/{org_id}/members/invite",
        data={"email": "already-here@example.com"},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert "error=" in resp.headers["location"]
    assert len(fake_email_sender.sent) == before


def test_without_email_the_inviter_gets_the_link_to_send_themselves(client, pg_conn, org_id, fake_email_sender):
    fake_email_sender.configured = False
    resp = client.post(f"/orgs/{org_id}/members/invite", data={"email": "no-email@example.com"},
                       follow_redirects=False)
    assert resp.status_code == 200  # rendered, so the link never sits in a URL
    match = re.search(r"/join#token=([A-Za-z0-9_-]+)", resp.text)
    assert match and "Send this link to no-email@example.com" in resp.text
    assert fake_email_sender.sent == []
    assert pg_conn.execute("SELECT 1 FROM org_member_invites WHERE org_id=%s AND email=%s",
                           (org_id, "no-email@example.com")).fetchone()


def test_the_only_owner_is_not_offered_to_demote_or_remove_themselves(client, org_id):
    page = client.get(f"/orgs/{org_id}/members").text
    assert "Demote to Member" not in page


def test_a_sent_invite_is_confirmed_and_listed_as_pending_until_accepted(client, pg_conn, org_id, fake_email_sender):
    resp = client.post(f"/orgs/{org_id}/members/invite", data={"email": "pending-person@example.com"})
    assert resp.status_code == 200
    assert "Invitation sent to pending-person@example.com" in resp.text
    assert "Waiting to join" in resp.text and "Invite pending" in resp.text
    token = re.search(r"/join#token=(\S+)", fake_email_sender.sent[0][2]).group(1)
    assert token not in resp.text
    client.post("/join", data={"token": token, "password": "long-secure-pass-123",
                               "confirm_password": "long-secure-pass-123"}, follow_redirects=False)
    assert "Waiting to join" not in client.get(f"/orgs/{org_id}/members").text


def test_an_expired_invite_shows_as_expired_and_a_foreign_id_confirms_nothing(client, pg_conn, org_id, fake_email_sender):
    client.post(f"/orgs/{org_id}/members/invite", data={"email": "late-person@example.com"}, follow_redirects=False)
    pg_conn.execute("UPDATE org_member_invites SET created_at = now() - interval '4 days', expires_at = now() - interval '1 day' "
                    "WHERE org_id = %s", (org_id,))
    page = client.get(f"/orgs/{org_id}/members").text
    assert "Link expired" in page and "Send again" in page
    other = webapp_queries.create_org_member_invite(pg_conn, str(pg_conn.execute(
        "INSERT INTO orgs (name) VALUES ('Elsewhere') RETURNING id").fetchone()["id"]), "elsewhere@example.com",
        str(pg_conn.execute("SELECT id FROM users LIMIT 1").fetchone()["id"]))
    page = client.get(f"/orgs/{org_id}/members?invite_sent={other['invite_id']}").text
    assert "elsewhere@example.com" not in page
    assert "Invitation sent" not in client.get(f"/orgs/{org_id}/members?invite_sent=not-a-uuid").text
