"""Tests for the worker's per-org LLM call cap (pmo_agents/worker/limits.py)."""

import json
from datetime import timedelta

from pmo_agents import agent_config
from pmo_agents.worker.limits import DEFAULT_LLM_CALLS_PER_24H, llm_call_allowance, llm_call_limit, llm_calls_used
from tests.fixtures.worker_fixtures import T0


def _record_run(conn, org_id, result, started_at, job="signal_scan"):
    conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
        "VALUES (%s, %s, %s, 'succeeded', %s, %s, %s::jsonb)",
        (job, str(org_id), str(org_id), started_at, started_at, json.dumps(result)),
    )


def _llm(calls):
    return {"llm": {"calls": calls}}


def test_the_default_limit_applies_until_an_org_overrides_it(pg_conn, org_id):
    assert llm_call_limit(pg_conn, org_id) == DEFAULT_LLM_CALLS_PER_24H

    agent_config.set_config(pg_conn, "worker", "limits", {"llm_calls_per_24h": 5}, org_id=org_id)

    assert llm_call_limit(pg_conn, org_id) == 5


def test_only_this_orgs_calls_in_the_last_24_hours_count(pg_conn, org_id):
    other_org = pg_conn.execute("INSERT INTO orgs (name) VALUES ('Other') RETURNING id").fetchone()["id"]
    _record_run(pg_conn, org_id, _llm(30), T0 - timedelta(hours=2))
    _record_run(pg_conn, org_id, _llm(12), T0 - timedelta(hours=23))
    _record_run(pg_conn, org_id, _llm(99), T0 - timedelta(hours=25))  # outside the window
    _record_run(pg_conn, other_org, _llm(77), T0 - timedelta(hours=1))  # a different org's

    assert llm_calls_used(pg_conn, org_id, T0) == 42


def test_runs_that_made_no_llm_calls_count_for_nothing(pg_conn, org_id):
    _record_run(pg_conn, org_id, {"tasks_created": 3}, T0, job="connector_sync")

    assert llm_calls_used(pg_conn, org_id, T0 + timedelta(minutes=1)) == 0


def test_the_allowance_is_what_is_left_and_never_negative(pg_conn, org_id):
    agent_config.set_config(pg_conn, "worker", "limits", {"llm_calls_per_24h": 10}, org_id=org_id)
    _record_run(pg_conn, org_id, _llm(4), T0 - timedelta(hours=1))
    assert llm_call_allowance(pg_conn, org_id, T0) == 6

    _record_run(pg_conn, org_id, _llm(20), T0 - timedelta(hours=1))
    assert llm_call_allowance(pg_conn, org_id, T0) == 0


def test_website_calls_count_toward_the_cap_from_the_start_of_the_window_day(pg_conn, org_id):
    from pmo_agents.llm_usage import record_on_demand

    _record_run(pg_conn, org_id, _llm(10), T0 - timedelta(hours=2))
    for _ in range(3):
        record_on_demand(pg_conn, org_id, 1, 1, day=T0.date())
    record_on_demand(pg_conn, org_id, 1, 1, day=(T0 - timedelta(days=1)).date())   # the window starts yesterday
    record_on_demand(pg_conn, org_id, 1, 1, day=(T0 - timedelta(days=2)).date())   # before the window

    assert llm_calls_used(pg_conn, org_id, T0) == 14


def test_an_orgs_own_limit_keeps_the_default_budget(pg_conn, org_id):
    from pmo_agents.worker.limits import monthly_budget_usd, set_limits

    set_limits(pg_conn, None, monthly_budget_usd=150)
    set_limits(pg_conn, org_id, llm_calls_per_24h=50)

    assert (llm_call_limit(pg_conn, org_id), monthly_budget_usd(pg_conn, org_id)) == (50, 150.0)

    set_limits(pg_conn, org_id, monthly_budget_usd=400)
    assert monthly_budget_usd(pg_conn, org_id) == 400.0
    assert llm_call_limit(pg_conn, org_id) == 50          # setting the budget kept the cap


def test_limits_are_validated_and_a_budget_can_be_removed(pg_conn, org_id):
    import pytest

    from pmo_agents.worker.limits import monthly_budget_usd, set_limits

    with pytest.raises(ValueError):
        set_limits(pg_conn, org_id, monthly_budget_usd=-1)
    with pytest.raises(ValueError):
        set_limits(pg_conn, org_id, llm_calls_per_24h=-1)

    set_limits(pg_conn, org_id, monthly_budget_usd=100)
    set_limits(pg_conn, org_id, clear_budget=True)
    assert monthly_budget_usd(pg_conn, org_id) is None


def _spend_20_dollars(conn, org_id):
    conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
        "VALUES ('signal_scan', %s, %s, 'succeeded', now(), now(), %s::jsonb)",
        (str(org_id), str(org_id), json.dumps({"llm": {"calls": 1, "input_tokens": 10_000_000, "output_tokens": 0}})),
    )


def test_reaching_the_monthly_budget_stops_background_ai_work(pg_conn, org_id, monkeypatch):
    from pmo_agents.config import settings
    from pmo_agents.worker.limits import budget_reached, set_limits, skipped_for_limit

    monkeypatch.setattr(settings, "llm_input_usd_per_million_tokens", 2.0)
    _spend_20_dollars(pg_conn, org_id)
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc)

    assert not budget_reached(pg_conn, org_id)  # no budget set: never stopped by one
    set_limits(pg_conn, org_id, monthly_budget_usd=50)
    assert not budget_reached(pg_conn, org_id) and llm_call_allowance(pg_conn, org_id, now) > 0

    set_limits(pg_conn, org_id, monthly_budget_usd=20)  # reached exactly
    assert budget_reached(pg_conn, org_id)
    assert llm_call_allowance(pg_conn, org_id, now) == 0
    assert skipped_for_limit(pg_conn, org_id) == {"skipped": "budget", "budget_usd": 20.0}

    set_limits(pg_conn, org_id, monthly_budget_usd=100)  # raising it lets work resume
    assert llm_call_allowance(pg_conn, org_id, now) > 0
    assert skipped_for_limit(pg_conn, org_id)["skipped"] == "llm_cap"


def test_zero_budget_denies_first_ai_call_before_any_spend(pg_conn, org_id):
    from datetime import datetime, timezone
    from pmo_agents.worker.limits import budget_reached, set_limits, monthly_budget_usd
    set_limits(pg_conn, org_id, llm_calls_per_24h=0, monthly_budget_usd=0)
    assert monthly_budget_usd(pg_conn, org_id) == 0.0
    assert budget_reached(pg_conn, org_id)
    assert llm_call_allowance(pg_conn, org_id, datetime.now(timezone.utc)) == 0
