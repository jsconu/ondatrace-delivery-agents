"""Daily analysis mode (pmo_agents/analysis_window.py): the paid jobs run only inside an analysis
window, which opens at the org's analysis time or on a refresh, and closes once reasoning has run."""

from __future__ import annotations

import dataclasses
from datetime import datetime, time, timedelta, timezone

import pytest

from pmo_agents import analysis_window
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.worker.jobs import JobContext, build_catalog
from pmo_agents.worker.runner import tick
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.worker_fixtures import T0, Clock, factory, open_test_transaction  # noqa: F401

PAID = ("signal_scan", "meeting_process", "project_cycle", "portfolio_cycle", "portfolio_reasoning")


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def daily_org(pg_conn, org_id):
    """An org with every paid job eligible: entitled, a finalized project, a waiting message and a
    queued meeting."""
    for agent in ("project_signals", "status", "portfolio"):
        grant_entitlement(pg_conn, org_id, agent)
    pg_conn.execute("UPDATE orgs SET automation_enabled = true, meeting_analysis_enabled = true, "
                    "analysis_mode = 'daily', analysis_time = '17:00', timezone = 'UTC' WHERE id = %s", (org_id,))
    seed_project(pg_conn, org_id, "Atlas")
    pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'email', 'Atlas slipped a week.')",
                    (org_id,))
    return org_id


def _job(name):
    return next(spec for spec in build_catalog() if spec.name == name)


def _listed(pg_conn, name, org_id, now=T0):
    """The worker lists scopes with its own clock (JobSpec.scopes), as tick() does."""
    return [s for s in _job(name).scopes(pg_conn, now) if s.org_id == org_id]


def _record(pg_conn, job_name, scope_key, org_id, at):
    pg_conn.execute("INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
                    "VALUES (%s, %s, %s, 'succeeded', %s, %s, '{}')", (job_name, scope_key, org_id, at, at))


def test_new_orgs_default_to_daily_at_five_pm(pg_conn, org_id):
    row = pg_conn.execute("SELECT analysis_mode, analysis_time FROM orgs WHERE id = %s", (org_id,)).fetchone()
    assert (row["analysis_mode"], row["analysis_time"]) == ("daily", time(17, 0))


def test_outside_a_window_no_paid_job_runs_for_a_daily_org(pg_conn, daily_org, clock):
    for name in PAID:
        assert _listed(pg_conn, name, daily_org) == [], name


def test_continuous_orgs_keep_their_own_schedules(pg_conn, daily_org, clock):
    analysis_window.set_schedule(pg_conn, daily_org, "continuous", time(17, 0))
    scan = _listed(pg_conn, "signal_scan", daily_org)
    assert scan and not scan[0].always_due


def test_window_opens_at_the_orgs_analysis_time_in_its_own_timezone(pg_conn, daily_org, clock):
    pg_conn.execute("UPDATE orgs SET timezone = 'America/Denver' WHERE id = %s", (daily_org,))
    # A brand-new org gets its first analysis straight away.
    assert analysis_window.scheduled_due(pg_conn, daily_org, T0)
    denver_1630 = datetime(2026, 9, 20, 22, 30, tzinfo=timezone.utc)  # 16:30 MDT
    # Yesterday's ran at 17:05 Denver time.
    analysis_window.open_new(pg_conn, daily_org, "scheduled", denver_1630 - timedelta(hours=24) + timedelta(minutes=35))
    pg_conn.execute("UPDATE analysis_windows SET closed_at = opened_at WHERE org_id = %s", (daily_org,))
    assert not analysis_window.scheduled_due(pg_conn, daily_org, denver_1630)  # 16:30 today: not yet
    assert not analysis_window.scheduled_due(pg_conn, daily_org, denver_1630 - timedelta(hours=1))
    assert analysis_window.scheduled_due(pg_conn, daily_org, denver_1630 + timedelta(minutes=31))  # 17:01


def test_a_refresh_does_not_count_as_the_daily_run(pg_conn, daily_org):
    analysis_window.open_new(pg_conn, daily_org, "refresh", T0)
    pg_conn.execute("UPDATE analysis_windows SET closed_at = opened_at WHERE org_id = %s", (daily_org,))
    assert analysis_window.scheduled_due(pg_conn, daily_org, T0 + timedelta(minutes=5))


def test_only_one_window_is_open_at_a_time(pg_conn, daily_org):
    assert analysis_window.open_new(pg_conn, daily_org, "scheduled", T0) is not None
    assert analysis_window.open_new(pg_conn, daily_org, "refresh", T0) is None


def test_inside_a_window_paid_work_drains_then_reasons_once(pg_conn, daily_org, clock):
    analysis_window.open_new(pg_conn, daily_org, "scheduled", T0)

    scan = _listed(pg_conn, "signal_scan", daily_org)
    assert scan and scan[0].always_due  # every tick until the backlog is read
    assert _listed(pg_conn, "project_cycle", daily_org) and _listed(pg_conn, "portfolio_cycle", daily_org)
    # Reasoning waits for the message to be read ...
    assert _listed(pg_conn, "portfolio_reasoning", daily_org) == []
    pg_conn.execute("UPDATE inbox_messages SET status = 'reviewed' WHERE org_id = %s", (daily_org,))
    assert _listed(pg_conn, "portfolio_reasoning", daily_org)
    # ... and runs once per window.
    _record(pg_conn, "portfolio_reasoning", daily_org, daily_org, T0 + timedelta(minutes=1))
    assert _listed(pg_conn, "portfolio_reasoning", daily_org) == []


def test_reasoning_stops_waiting_for_a_backlog_after_the_drain_limit(pg_conn, daily_org, clock):
    analysis_window.open_new(pg_conn, daily_org, "scheduled", T0)
    clock.advance(minutes=46)
    assert _listed(pg_conn, "portfolio_reasoning", daily_org, clock.now)


def _close(pg_conn, clock):
    spec = _job("analysis_window_close")
    return tick([spec], JobContext(clock=clock), factory(pg_conn), clock)


def test_window_closes_after_reasoning_and_not_before(pg_conn, daily_org, clock):
    analysis_window.open_new(pg_conn, daily_org, "scheduled", T0)
    clock.advance(minutes=1)
    _close(pg_conn, clock)
    assert analysis_window.open_window(pg_conn, daily_org) is not None
    _record(pg_conn, "portfolio_reasoning", daily_org, daily_org, clock.now)
    _close(pg_conn, clock)
    assert analysis_window.open_window(pg_conn, daily_org) is None
    assert analysis_window.last_closed(pg_conn, daily_org)["close_reason"] == "done"


def test_a_stuck_window_closes_at_the_limit(pg_conn, daily_org, clock):
    analysis_window.open_new(pg_conn, daily_org, "scheduled", T0)
    clock.advance(hours=3)
    _close(pg_conn, clock)
    assert analysis_window.last_closed(pg_conn, daily_org)["close_reason"] == "timed_out"


def test_a_full_tick_opens_runs_and_closes_the_window(pg_conn, daily_org, clock):
    """The worker on its own: the window opens, the free and paid jobs run in catalog order, and
    with nothing left waiting it closes in the same tick. The test LLM is the simulated stand-in."""
    from pmo_agents.llm_simulated import SimulatedClient
    pg_conn.execute("UPDATE inbox_messages SET status = 'reviewed' WHERE org_id = %s", (daily_org,))
    ctx = dataclasses.replace(JobContext(llm_client=SimulatedClient()), clock=clock)
    outcomes = tick(build_catalog(), ctx, factory(pg_conn), clock)
    ran = {(o.job, o.status) for o in outcomes if o.scope_key == daily_org}
    assert ("analysis_window_open", "succeeded") in ran
    assert ("portfolio_reasoning", "succeeded") in ran
    assert ("analysis_window_close", "succeeded") in ran
    assert analysis_window.open_window(pg_conn, daily_org) is None
    # Nothing paid runs again until the next analysis time.
    clock.advance(minutes=30)
    pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body) VALUES (%s, 'email', 'Atlas is blocked.')",
                    (daily_org,))
    later = tick(build_catalog(), ctx, factory(pg_conn), clock)
    assert not [o for o in later if o.job in PAID and o.scope_key == daily_org and o.status == "succeeded"]


def test_estimate_is_free_in_simulated_mode_and_priced_otherwise(pg_conn, daily_org, monkeypatch):
    from pmo_agents import llm_router
    monkeypatch.setattr(llm_router, "simulated", lambda: True)
    assert analysis_window.estimate(pg_conn, daily_org)["high_usd"] == 0.0
    monkeypatch.setattr(llm_router, "simulated", lambda: False)
    est = analysis_window.estimate(pg_conn, daily_org)
    assert est["messages"] == 1 and 0 < est["low_usd"] <= est["high_usd"]


def test_status_reports_analyzed_through_and_what_arrived_since(pg_conn, daily_org):
    analysis_window.open_new(pg_conn, daily_org, "scheduled", T0)
    pg_conn.execute("UPDATE analysis_windows SET closed_at = %s WHERE org_id = %s", (T0, daily_org))
    pg_conn.execute("UPDATE inbox_messages SET created_at = %s WHERE org_id = %s", (T0 - timedelta(hours=1), daily_org))
    pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body, created_at) VALUES (%s, 'email', 'new', %s)",
                    (daily_org, T0 + timedelta(hours=1)))
    status = analysis_window.status(pg_conn, daily_org, "viewer", now=T0 + timedelta(hours=2))
    assert status["analyzed_through"] == T0 and status["arrived_since"] == 1
    assert status["time_label"] == "5:00 pm" and status["running"] is None



def test_twice_daily_opens_a_morning_window_too(pg_conn, daily_org):
    analysis_window.set_schedule(pg_conn, daily_org, "twice_daily", time(17, 0), time(7, 0))
    analysis_window.open_new(pg_conn, daily_org, "scheduled", T0.replace(hour=17, minute=2) - timedelta(days=1))
    pg_conn.execute("UPDATE analysis_windows SET closed_at = opened_at WHERE org_id = %s", (daily_org,))
    assert not analysis_window.scheduled_due(pg_conn, daily_org, T0.replace(hour=6, minute=55))
    assert analysis_window.scheduled_due(pg_conn, daily_org, T0.replace(hour=7, minute=1))
    assert analysis_window.status(pg_conn, daily_org, "viewer", now=T0.replace(hour=8))["schedule_label"] == "7:00 am and 5:00 pm"


def test_monthly_estimates_scale_with_people_and_rank_by_frequency(pg_conn, daily_org):
    est = analysis_window.monthly_estimates(pg_conn, daily_org)
    assert est["daily"] <= est["twice_daily"] < est["continuous"] and est["continuous_extra"] > 0


def test_a_refresh_in_continuous_mode_is_declined(pg_conn, daily_org):
    analysis_window.set_schedule(pg_conn, daily_org, "continuous", time(17, 0))
    owner = {"is_owner": True}
    assert analysis_window.request_refresh(pg_conn, daily_org, owner, None, T0) == "continuous"
    assert analysis_window.open_window(pg_conn, daily_org) is None


def test_refresh_outcomes(pg_conn, daily_org):
    member, owner = {"is_owner": False, "is_admin": False}, {"is_owner": True}
    assert analysis_window.request_refresh(pg_conn, daily_org, member, None, T0) == "forbidden"
    assert analysis_window.request_refresh(pg_conn, daily_org, owner, None, T0) == "opened"
    assert analysis_window.request_refresh(pg_conn, daily_org, owner, None, T0) == "joined"


def test_the_review_day_trigger_follows_the_python_window_rules(pg_conn):
    """Migration 120's trigger restates two window rules in SQL. If MAX_WINDOW or the scheduled
    modes change in analysis_window.py, this fails until the trigger is updated by a new migration."""
    source = pg_conn.execute(
        "SELECT pg_get_functiondef('assign_attention_review_day'::regproc) AS src").fetchone()["src"]
    hours = int(analysis_window.MAX_WINDOW.total_seconds() // 3600)
    assert f"interval '{hours} hours'" in source
    scheduled = [m for m in analysis_window.MODES if m != analysis_window.CONTINUOUS]
    assert "IN (" + ", ".join(f"'{m}'" for m in scheduled) + ")" in source


def test_new_item_count_leaves_out_other_peoples_private_sources(pg_conn, daily_org):
    owner, other = (str(pg_conn.execute(
        "INSERT INTO users (email, password_hash) VALUES (%s, 'x') RETURNING id", (email,)).fetchone()["id"])
        for email in ("owner@example.com", "other@example.com"))
    for uid in (owner, other):
        pg_conn.execute("INSERT INTO user_orgs (user_id, org_id) VALUES (%s, %s)", (uid, daily_org))
    analysis_window.open_new(pg_conn, daily_org, "scheduled", T0)
    pg_conn.execute("UPDATE analysis_windows SET closed_at = %s WHERE org_id = %s", (T0, daily_org))
    pg_conn.execute("UPDATE inbox_messages SET created_at = %s WHERE org_id = %s", (T0 - timedelta(hours=1), daily_org))
    pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body, created_at) VALUES (%s, 'email', 'shared', %s)",
                    (daily_org, T0 + timedelta(hours=1)))
    pg_conn.execute("INSERT INTO inbox_messages (org_id, source, body, created_at, is_personal, owner_user_id) "
                    "VALUES (%s, 'email', 'private', %s, true, %s)", (daily_org, T0 + timedelta(hours=1), owner))
    at = T0 + timedelta(hours=2)
    assert analysis_window.status(pg_conn, daily_org, owner, now=at)["arrived_since"] == 2
    assert analysis_window.status(pg_conn, daily_org, other, now=at)["arrived_since"] == 1
