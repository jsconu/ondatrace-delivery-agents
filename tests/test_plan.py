"""The Plan module is the one place that decides what a plan may see and do (src/pmo_agents/plan.py)."""
import pytest

from pmo_agents.billing.lite_policy import AccountPlan, DEFAULT_LITE_LIMITS
from pmo_agents.billing.lite_store import create_lite_plan
from pmo_agents.plan import CAPABILITY_PAGES, FREE_ASSISTANT_WRITES, Plan, capability_for, plan_for, user_is_free_only

FREE, TEAM, OTHER = Plan(AccountPlan.LITE), Plan(AccountPlan.TEAM), Plan(None)


def test_a_free_plan_has_none_of_the_team_capabilities_and_others_have_all():
    for capability in CAPABILITY_PAGES:
        assert not FREE.allows(capability), capability
        assert TEAM.allows(capability) and OTHER.allows(capability), capability
    with pytest.raises(KeyError):
        FREE.allows("portfolioo")


@pytest.mark.parametrize("path,capability", [
    ("/orgs/o/portfolio", "portfolio"), ("/orgs/o/portfolio/reviews/r1", "portfolio"),
    ("/orgs/o/members/add", "team_admin"), ("/orgs/o/usage", "usage"), ("/orgs/o/automation/toggle", "automation"),
    ("/orgs/o/memory", "shared_memory"), ("/orgs/o/decisions", "shared_memory"), ("/orgs/o/activity", "activity"),
    ("/orgs/o/meetings", "meetings"), ("/orgs/o/sources/slack", "connectors"),
    ("/orgs/o/projects/import", "project_import"), ("/orgs/o/projects/groups", "project_groups"),
    ("/orgs/o/projects/p/people", "project_people"), ("/orgs/o/projects/p/groups/add", "project_groups"),
    ("/orgs/o/calendar", "personal_tools"),
    ("/orgs/o/attention/finding/f/send-message", "sending"),
])
def test_pages_belong_to_one_capability(path, capability):
    assert capability_for(path) == capability
    assert not FREE.page_open(path) and TEAM.page_open(path) and OTHER.page_open(path)


@pytest.mark.parametrize("path", [
    "/orgs/o/today", "/orgs/o/today/history", "/orgs/o/projects", "/orgs/o/projects/p", "/orgs/o/sources",
    "/orgs/o/settings", "/orgs/o/welcome", "/orgs/o/assistant-activity", "/orgs/o/attention/x/seen",
    "/orgs/o/lite/projects/new", "/orgs/o/billing/start",
])
def test_the_free_loop_is_never_a_capability(path):
    assert capability_for(path) is None and FREE.page_open(path)


def test_assistant_writes_on_the_free_plan_are_its_own_work_only():
    for tool in FREE_ASSISTANT_WRITES:
        assert FREE.may_call(tool)
    for tool in ("add_signal", "decide_proposal", "prepare_followup_message", "send_followup_message",
                 "schedule_followup_meeting", "submit_triage_result"):
        assert not FREE.may_call(tool) and TEAM.may_call(tool)
    assert "free plan" in FREE.refusal("add_signal")


def test_only_the_free_plan_has_limits():
    assert FREE.limits == DEFAULT_LITE_LIMITS and TEAM.limits is None and OTHER.limits is None


def test_plan_for_reads_the_one_table(pg_conn, org_id):
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL "
                    "WHERE id=%s", (org_id,))
    assert plan_for(pg_conn, org_id) == OTHER
    assert create_lite_plan(pg_conn, org_id)
    assert plan_for(pg_conn, org_id).is_free


def test_a_person_is_free_only_when_every_org_they_belong_to_is_free(pg_conn, org_id, member_id):
    pg_conn.execute("UPDATE orgs SET billing_exempt=false, stripe_customer_id=NULL, stripe_subscription_id=NULL "
                    "WHERE id=%s", (org_id,))
    assert not user_is_free_only(pg_conn, member_id)
    assert create_lite_plan(pg_conn, org_id)
    assert user_is_free_only(pg_conn, member_id)
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Paid org') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (member_id, other))
    assert not user_is_free_only(pg_conn, member_id)


def test_only_the_free_plan_is_sent_away_from_sources():
    assert FREE.moved_to("/orgs/o1/sources") == "/orgs/o1/welcome"
    assert FREE.moved_to("/orgs/o1/sources/") == "/orgs/o1/welcome"
    assert FREE.moved_to("/orgs/o1/today") is None
    assert TEAM.moved_to("/orgs/o1/sources") is None and OTHER.moved_to("/orgs/o1/sources") is None
