"""The paid next step shown where a plan blocks something (billing/upgrade_offer.py, issue #142)."""
from pmo_agents.billing.upgrade_offer import PROJECTS, TEAMMATES, offer_for
from pmo_agents.config import settings


def _org(pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_subscription_id=NULL WHERE id=%s", (org_id,))


def _prices(monkeypatch, solo="", team=""):
    monkeypatch.setattr(settings, "stripe_price_solo", solo)
    monkeypatch.setattr(settings, "stripe_price_agent_small", team)
    monkeypatch.setattr(settings, "stripe_price_agent_medium", "")


def test_projects_offer_solo_first_and_teammates_offer_team(pg_conn, org_id, monkeypatch):
    _org(pg_conn, org_id)
    _prices(monkeypatch, solo="price_s", team="price_t")
    projects = offer_for(pg_conn, org_id, PROJECTS)
    assert projects.plan == "Solo" and "$19 a month" in projects.sentence
    assert f"{settings.signup_trial_days}-day free trial" in projects.for_owner and "card" in projects.for_owner
    teammates = offer_for(pg_conn, org_id, TEAMMATES)
    assert teammates.plan == "Team" and "up to 5 people" in teammates.sentence


def test_nothing_is_offered_that_checkout_cannot_sell(pg_conn, org_id, monkeypatch):
    _org(pg_conn, org_id)
    _prices(monkeypatch, solo="price_s", team="")
    assert offer_for(pg_conn, org_id, TEAMMATES) is None      # Solo cannot invite anyone
    assert offer_for(pg_conn, org_id, PROJECTS).plan == "Solo"
    _prices(monkeypatch, solo="", team="")
    assert offer_for(pg_conn, org_id, PROJECTS) is None
    _prices(monkeypatch, solo="", team="price_t")
    assert offer_for(pg_conn, org_id, PROJECTS).plan == "Team"  # no Solo yet: Team also lifts the project cap


def test_a_subscribed_or_exempt_account_gets_no_offer_and_a_member_is_sent_to_the_owner(pg_conn, org_id, monkeypatch):
    _prices(monkeypatch, solo="price_s", team="price_t")
    assert offer_for(pg_conn, org_id, PROJECTS) is None      # the shared test org is billing-exempt
    _org(pg_conn, org_id)
    member = offer_for(pg_conn, org_id, PROJECTS, is_owner=False)
    assert member.message.startswith("Ask your workspace owner.") and "free trial" not in member.message
    pg_conn.execute("UPDATE orgs SET stripe_subscription_id='sub_x' WHERE id=%s", (org_id,))
    assert offer_for(pg_conn, org_id, PROJECTS) is None


def test_the_trial_is_not_promised_to_an_account_that_has_had_one(pg_conn, org_id, monkeypatch):
    _org(pg_conn, org_id)
    _prices(monkeypatch, solo="price_s")
    monkeypatch.setattr(settings, "signup_trial_days", 0)
    assert "free trial" not in offer_for(pg_conn, org_id, PROJECTS).for_owner
