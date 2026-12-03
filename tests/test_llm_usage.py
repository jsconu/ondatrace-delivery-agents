from datetime import date, timedelta

import pytest

from pmo_agents import llm_usage
from pmo_agents.llm_client import LLMTurnResult


class _Inner:
    def send(self, system, messages, tools):
        return LLMTurnResult(text="ok", tool_calls=[], stop_reason="end_turn", raw_content=[],
                             input_tokens=120, output_tokens=30, web_searches=2)


def _usage(conn, org_id):
    return next(u for u in llm_usage.usage_by_org(conn, days=30) if u["org_id"] == org_id)


def test_on_demand_calls_add_up_per_org_per_day(pg_conn, org_id):
    llm_usage.record_on_demand(pg_conn, org_id, 100, 10)
    llm_usage.record_on_demand(pg_conn, org_id, 50, 5)
    row = pg_conn.execute("SELECT * FROM on_demand_llm_usage WHERE org_id = %s", (org_id,)).fetchone()
    assert (row["calls"], row["input_tokens"], row["output_tokens"]) == (2, 150, 15)


def test_usage_combines_background_and_on_demand_and_skips_old_days(pg_conn, org_id):
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) VALUES "
        "('signal_scan', 'a', %s, 'succeeded', now(), now(), '{\"llm\": {\"calls\": 4, \"input_tokens\": 400, \"output_tokens\": 40}}'), "
        "('signal_scan', 'b', %s, 'succeeded', now() - interval '40 days', now(), '{\"llm\": {\"calls\": 9, \"input_tokens\": 9, \"output_tokens\": 9}}'), "
        "('connector_sync', 'c', %s, 'succeeded', now(), now(), '{}')",
        (org_id, org_id, org_id),
    )
    llm_usage.record_on_demand(pg_conn, org_id, 100, 10)
    llm_usage.record_on_demand(pg_conn, org_id, 7, 7, day=date.today() - timedelta(days=40))

    u = _usage(pg_conn, org_id)

    assert (u["background_calls"], u["on_demand_calls"]) == (4, 1)
    assert (u["input_tokens"], u["output_tokens"]) == (500, 50)
    assert u["cost_usd"] == llm_usage.estimated_cost_usd(500, 50)


def test_web_searches_are_counted_and_priced_per_search(pg_conn, org_id, monkeypatch):
    import json

    from pmo_agents.config import settings

    monkeypatch.setattr(settings, "llm_input_usd_per_million_tokens", 2.0)
    monkeypatch.setattr(settings, "llm_output_usd_per_million_tokens", 10.0)
    monkeypatch.setattr(settings, "web_search_usd_per_thousand", 10.0)
    llm = {"calls": 3, "input_tokens": 1000000, "output_tokens": 0, "web_searches": 150}
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
        "VALUES ('industry_watch', %s, %s, 'succeeded', now(), now(), %s::jsonb)",
        (org_id, org_id, json.dumps({"llm": llm})),
    )
    llm_usage.record_on_demand(pg_conn, org_id, 0, 100000, web_searches=50)

    u = _usage(pg_conn, org_id)

    # $2 for the input tokens, $1 for the output tokens, $2 for 200 searches at $10 per 1,000.
    assert u["web_searches"] == 200 and round(u["cost_usd"], 2) == 5.00
    assert round(u["cost_per_month_usd"], 2) == 5.00   # 30 days' worth over a 30-day window
    assert llm_usage.job_cost(pg_conn, org_id, ["industry_watch"]) == {"runs": 1, "web_searches": 150, "cost_usd": 3.5}


def test_usage_can_be_read_for_one_org(pg_conn, org_id):
    pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other')")
    assert [u["org_id"] for u in llm_usage.usage_by_org(pg_conn, org_id=org_id)] == [org_id]


def test_an_org_with_no_ai_use_shows_zero(pg_conn, org_id):
    u = _usage(pg_conn, org_id)
    assert (u["background_calls"], u["on_demand_calls"], u["cost_usd"]) == (0, 0, 0)


def test_recording_client_records_each_call_and_never_breaks_the_page(monkeypatch, pg_conn, org_id):
    from contextlib import contextmanager

    import pmo_agents.db

    @contextmanager
    def _same_conn():
        yield pg_conn

    monkeypatch.setattr(pmo_agents.db, "get_conn", _same_conn)
    monkeypatch.setattr(pg_conn, "commit", lambda: None)  # keep the test's transaction
    client = llm_usage.RecordingLLMClient(_Inner(), org_id)
    assert client.send("s", [], []).text == "ok"
    row = pg_conn.execute(
        "SELECT calls, input_tokens, web_searches FROM on_demand_llm_usage WHERE org_id = %s", (org_id,)
    ).fetchone()
    assert (row["calls"], row["input_tokens"], row["web_searches"]) == (1, 120, 2)

    @contextmanager
    def _broken():
        raise RuntimeError("database is down")
        yield

    monkeypatch.setattr(pmo_agents.db, "get_conn", _broken)
    assert client.send("s", [], []).text == "ok"


def test_the_website_records_ai_calls_only_on_an_orgs_pages(monkeypatch, org_id):
    from types import SimpleNamespace

    from webapp import deps

    monkeypatch.setattr(deps, "default_client", _Inner)
    on_org_page = deps.get_llm_client(SimpleNamespace(path_params={"org_id": org_id}))
    assert isinstance(on_org_page, llm_usage.RecordingLLMClient)
    assert isinstance(deps.get_llm_client(SimpleNamespace(path_params={})), _Inner)
    assert isinstance(deps.get_llm_client(SimpleNamespace(path_params={"org_id": "not-an-id"})), _Inner)


@pytest.fixture()
def budget_client(monkeypatch, pg_conn, org_id):
    from contextlib import contextmanager
    from pmo_agents import db

    @contextmanager
    def same_conn():
        yield pg_conn

    monkeypatch.setattr(db, "get_conn", same_conn)
    monkeypatch.setattr(pg_conn, "commit", lambda: None)
    inner = _Inner()
    inner.calls = 0
    original = inner.send
    def send(*args):
        inner.calls += 1
        return original(*args)
    inner.send = send
    return llm_usage.RecordingLLMClient(inner, org_id, enforce_budget=True), inner


def test_budget_blocks_next_turn_and_resumes_after_limit_raised(pg_conn, org_id, budget_client):
    from pmo_agents.worker.limits import set_limits
    client, inner = budget_client
    cost = llm_usage.estimated_cost_usd(120, 30, 2)
    set_limits(pg_conn, org_id, monthly_budget_usd=cost)
    assert client.send("s", [], []).text == "ok"
    with pytest.raises(llm_usage.AIBudgetReachedError):
        client.send("s", [], [])
    assert inner.calls == 1
    set_limits(pg_conn, org_id, monthly_budget_usd=cost * 3)
    client.send("s", [], [])
    assert inner.calls == 2


def test_budget_counts_background_usage_and_does_not_charge_blocked_call(pg_conn, org_id, budget_client):
    from pmo_agents.worker.limits import set_limits
    client, inner = budget_client
    pg_conn.execute("INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) VALUES ('signal_scan', 'budget', %s, 'succeeded', now(), now(), '{\"llm\": {\"input_tokens\":1000000}}')", (org_id,))
    set_limits(pg_conn, org_id, monthly_budget_usd=0.01)
    with pytest.raises(llm_usage.AIBudgetReachedError):
        client.send("s", [], [])
    assert inner.calls == 0
    assert _usage(pg_conn, org_id)["on_demand_calls"] == 0


def test_budget_check_fails_closed_before_vendor_call(monkeypatch, budget_client):
    from contextlib import contextmanager
    from pmo_agents import db
    client, inner = budget_client
    @contextmanager
    def broken():
        raise RuntimeError("database unavailable")
        yield
    monkeypatch.setattr(db, "get_conn", broken)
    with pytest.raises(llm_usage.AIUsageLimitError, match="could not be checked"):
        client.send("s", [], [])
    assert inner.calls == 0


def test_budget_is_org_scoped_and_unset_budget_allows_calls(pg_conn, org_id, budget_client):
    from pmo_agents.worker.limits import set_limits
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other budget') RETURNING id").fetchone()["id"])
    set_limits(pg_conn, other, monthly_budget_usd=0.001)
    llm_usage.record_on_demand(pg_conn, other, 1000000, 0)
    client, inner = budget_client
    client.send("s", [], [])
    assert inner.calls == 1


def test_global_help_uses_validated_navigation_org(monkeypatch, org_id):
    from types import SimpleNamespace
    from webapp import deps
    monkeypatch.setattr(deps, "default_client", _Inner)
    client = deps.get_llm_client(SimpleNamespace(path_params={}, state=SimpleNamespace(nav_org_id=org_id)))
    assert isinstance(client, llm_usage.RecordingLLMClient)
    assert client._org_id == org_id and client._enforce_budget
