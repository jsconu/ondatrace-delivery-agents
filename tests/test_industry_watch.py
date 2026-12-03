import pytest

from pmo_agents.industry_watch import tools
from pmo_agents.industry_watch.brief import Brief
from pmo_agents.industry_watch.agent import run_industry_watch
from pmo_agents.llm_client import LLMTurnResult, ToolCall
from tests.fixtures.personas import FakeLLMClient

RULE_URL = "https://example.gov/news/portal-mfa-rule"


def _project(conn, org_id, name="Portal 2.0"):
    return str(conn.execute(
        "INSERT INTO projects (org_id, project_name, status) VALUES (%s, %s, 'finalized') RETURNING id", (org_id, name),
    ).fetchone()["id"])


def _enable(conn, org_id):
    tools.save_profile(conn, org_id, True, {"industry": "Healthcare software", "topics": "SSO, patient portals"})


def _turn(calls, search_results=(), stop="tool_use"):
    tool_calls = [ToolCall(id=cid, name=name, input=inp) for cid, name, inp in calls]
    raw = [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in tool_calls]
    return LLMTurnResult(text="", tool_calls=tool_calls, stop_reason=stop, raw_content=raw or [{"type": "text", "text": "."}],
                         search_results=list(search_results))


def _item(project_id, url=RULE_URL, **overrides):
    return {"url": url, "title": "New rule requires multi-factor sign-in for patient portals", "source_name": "Example agency",
            "kind": "regulation", "urgency": "act", "project_ids": [project_id],
            "summary": "Portals must offer multi-factor sign-in from next spring.",
            "why_it_matters": "Portal 2.0 is building SSO now.", "suggested_action": "Review Portal 2.0's charter and scope.",
            "influence": "A new rule requires multi-factor sign-in, so Portal 2.0's SSO work has to include it.",
            "people_side": ["Support will need a module on sign-in codes."], **overrides}


def test_disabled_or_empty_orgs_are_skipped(pg_conn, org_id):
    assert run_industry_watch(pg_conn, org_id, FakeLLMClient([])) == {"skipped": "industry_watch_disabled"}
    _enable(pg_conn, org_id)
    assert run_industry_watch(pg_conn, org_id, FakeLLMClient([])) == {"skipped": "no_active_projects"}


def test_records_only_grounded_items_about_real_projects(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    _enable(pg_conn, org_id)
    llm = FakeLLMClient([
        _turn([], search_results=[{"url": RULE_URL, "title": "Rule"}], stop="pause_turn"),
        _turn([
            ("1", "record_item", _item(project_id)),
            ("2", "record_item", _item(project_id, url="https://made-up.example/never-searched")),
            ("3", "record_item", _item("00000000-0000-0000-0000-000000000000", url=RULE_URL)),
        ]),
        _turn([("4", "finish", {})]),
    ])

    assert run_industry_watch(pg_conn, org_id, llm) == {"items": 1, "searches_seen": 1}

    [item] = Brief(pg_conn, org_id).stories()
    assert item["url"] == RULE_URL and item["projects"][0]["name"] == "Portal 2.0"
    assert item["people_side"] == [["Support will need a module on sign-in codes.", "inference"]]
    assert Brief(pg_conn, org_id).needs_action()[0]["influence"].startswith("A new rule requires")
    errors = str(llm.sent_messages_log[2])
    assert "not returned by your web search" in errors and "already recorded" in errors
    assert tools.fetch_profile(pg_conn, org_id)["last_run_at"] is not None


def test_items_need_the_people_side_and_an_influence_line(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    _enable(pg_conn, org_id)
    llm = FakeLLMClient([
        _turn([("1", "record_item", _item(project_id, people_side=[])),
               ("2", "record_item", _item(project_id, influence=""))], search_results=[{"url": RULE_URL}]),
        _turn([("3", "finish", {})]),
    ])
    assert run_industry_watch(pg_conn, org_id, llm)["items"] == 0
    errors = str(llm.sent_messages_log[1])
    assert "people side" in errors and "influence is required" in errors


def test_web_search_is_offered_with_a_cap(pg_conn, org_id):
    _project(pg_conn, org_id)
    _enable(pg_conn, org_id)
    seen = {}

    class Spy(FakeLLMClient):
        def send(self, system, messages, tools):
            seen["tools"] = tools
            return super().send(system, messages, tools)

    run_industry_watch(pg_conn, org_id, Spy([_turn([("1", "finish", {})])]))
    search = seen["tools"][0]
    assert search["type"].startswith("web_search") and search["max_uses"] > 0


def test_a_cut_off_reply_keeps_its_complete_items_and_continues(pg_conn, org_id):
    project_id = _project(pg_conn, org_id)
    _enable(pg_conn, org_id)
    llm = FakeLLMClient([
        _turn([("1", "record_item", _item(project_id)), ("2", "record_item", {})],
              search_results=[{"url": RULE_URL}], stop="max_tokens"),
        _turn([("3", "finish", {})]),
    ])
    assert run_industry_watch(pg_conn, org_id, llm)["items"] == 1
    assert "cut off" in str(llm.sent_messages_log[1])


@pytest.fixture(autouse=True)
def _purchased_industry_insights(pg_conn, org_id):
    from pmo_agents.entitlements import grant_entitlement
    grant_entitlement(pg_conn, org_id, "industry_watch")
