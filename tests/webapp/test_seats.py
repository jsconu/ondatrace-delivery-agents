"""Seat caps by team size: Team 5, PMO 15 (pmo_agents/billing/seats.py)."""

import pytest

import hashlib

from pmo_agents.billing import plans, seats
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.config import settings
from webapp import queries


@pytest.fixture
def tiers_on(monkeypatch):
    for tier in ("small", "medium"):
        monkeypatch.setattr(settings, f"stripe_price_agent_{tier}", f"price_agent_{tier}")


def _paying(pg_conn, org_id, tier, subscription_id=None):
    pg_conn.execute("UPDATE orgs SET billing_exempt = false, plan_tier = %s, stripe_subscription_id = %s, "
                    "stripe_customer_id = 'cus_seats' "
                    "WHERE id = %s", (tier, subscription_id, org_id))
    for agent in plans.CORE_AGENTS:
        grant_entitlement(pg_conn, org_id, agent)


def _invite(pg_conn, org_id, email, by):
    return queries.create_org_member_invite(pg_conn, org_id, email, str(by["id"]))


def test_a_team_plan_can_have_five_people_counting_invitations(pg_conn, org_id, tiers_on, test_user):
    _paying(pg_conn, org_id, "small")
    for n in range(2, 5):
        _invite(pg_conn, org_id, f"p{n}@example.com", test_user)
    _invite(pg_conn, org_id, "p5@example.com", test_user)
    with pytest.raises(seats.SeatLimitReached, match="Team plan covers 5 people"):
        _invite(pg_conn, org_id, "p6@example.com", test_user)
    _invite(pg_conn, org_id, "p5@example.com", test_user)  # re-sending an invitation takes no new seat


def test_adding_an_existing_account_is_capped_too(pg_conn, org_id, tiers_on, test_user):
    _paying(pg_conn, org_id, "small")
    for n in range(2, 6):
        _invite(pg_conn, org_id, f"p{n}@example.com", test_user)
    queries.create_user(pg_conn, "loner@example.com", "x", [])
    with pytest.raises(seats.SeatLimitReached):
        queries.add_existing_user_to_org(pg_conn, org_id, "loner@example.com")
    assert queries.add_existing_user_to_org(pg_conn, org_id, test_user["email"])["added"] is False


def test_teams_with_no_tier_have_no_cap(pg_conn, org_id, tiers_on, test_user):
    for n in range(5):  # the shared test org is billing-exempt, like an invoiced or pilot team
        _invite(pg_conn, org_id, f"p{n}@example.com", test_user)
    assert seats.seat_status(pg_conn, org_id) is None


def test_a_team_over_its_cap_keeps_everyone_but_cant_add(pg_conn, org_id, tiers_on, test_user):
    _paying(pg_conn, org_id, "medium")
    for n in range(4):
        _invite(pg_conn, org_id, f"p{n}@example.com", test_user)
    _paying(pg_conn, org_id, "small")
    status = seats.seat_status(pg_conn, org_id)
    assert status.used == 5 and status.full
    with pytest.raises(seats.SeatLimitReached):
        _invite(pg_conn, org_id, "more@example.com", test_user)


def test_the_webhook_sets_the_tier_and_a_flat_price_clears_it(pg_conn, org_id, tiers_on, monkeypatch):
    from webapp.routes.billing import _reconcile_entitlements
    pg_conn.execute("UPDATE orgs SET billing_exempt = false WHERE id = %s", (org_id,))
    sub = lambda *ids: {"status": "active", "items": {"data": [{"price": {"id": i}} for i in ids]}}
    tier = lambda: pg_conn.execute("SELECT plan_tier FROM orgs WHERE id = %s", (org_id,)).fetchone()["plan_tier"]
    _reconcile_entitlements(pg_conn, org_id, sub("price_agent_medium"))
    assert tier() == "medium"
    monkeypatch.setattr(settings, "stripe_price_agent", "price_agent_flat")
    _reconcile_entitlements(pg_conn, org_id, sub("price_agent_flat"))
    assert tier() is None


def test_a_full_team_sees_the_move_up_offer_and_moving_up_swaps_every_price(
        client, pg_conn, org_id, tiers_on, test_user, fake_stripe_client):
    url = fake_stripe_client.create_checkout_session(
        "cus_1", org_id, ["price_agent_small"], "s", "c")
    sub_id = fake_stripe_client.checkout_sessions[-1]["subscription_id"]
    _paying(pg_conn, org_id, "small", sub_id)
    for n in range(2, 6):
        _invite(pg_conn, org_id, f"p{n}@example.com", test_user)

    page = client.get(f"/orgs/{org_id}/members").text
    assert "5 of 5 people on your Team plan" in page
    assert "Move up to PMO" in page and "$99 a month" in page

    resp = client.post(f"/orgs/{org_id}/members/invite", data={"email": "four@example.com"}, follow_redirects=False)
    assert "error=" in resp.headers["location"]

    resp = client.post(f"/orgs/{org_id}/billing/move-up", follow_redirects=False)
    assert resp.status_code == 303
    prices = {i["price"]["id"] for i in fake_stripe_client.subscriptions[sub_id]["items"]["data"]}
    assert prices == {"price_agent_medium"}
    assert seats.seat_status(pg_conn, org_id).tier.key == "medium"
    resp = client.post(f"/orgs/{org_id}/members/invite", data={"email": "four@example.com"}, follow_redirects=False)
    assert "error=" not in resp.headers["location"]


def test_a_full_pmo_plan_is_pointed_to_an_enterprise_plan(client, pg_conn, org_id, tiers_on, test_user):
    _paying(pg_conn, org_id, "medium")
    for n in range(14):
        pg_conn.execute(
            "INSERT INTO org_member_invites(org_id,email,token_hash,invited_by,expires_at) "
            "VALUES (%s, %s, %s, %s, now() + interval '1 day')",
            (org_id, f"p{n}@example.com", hashlib.sha256(f"h{n}".encode()).hexdigest(), test_user["id"]))
    with pytest.raises(seats.SeatLimitReached, match="enterprise plan"):
        _invite(pg_conn, org_id, "more@example.com", test_user)
    assert "enterprise plan" in client.get(f"/orgs/{org_id}/members").text


def test_lite_owner_cannot_invite_a_second_member_and_duplicate_is_idempotent(
    pg_conn, org_id, test_user,
):
    from pmo_agents.billing.lite_store import create_lite_plan
    pg_conn.execute(
        "UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, "
        "stripe_subscription_id=NULL WHERE id=%s", (org_id,),
    )
    assert create_lite_plan(pg_conn, org_id)
    # Checking an already-existing member doesn't consume another seat.
    assert seats.check_room_for(pg_conn, org_id, test_user["email"]) is None
    with pytest.raises(seats.SeatLimitReached):
        _invite(pg_conn, org_id, "second@example.com", test_user)
    assert seats.seats_used(pg_conn, org_id) == 1
