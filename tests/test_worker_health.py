"""What pmo_agents/worker/health.py finds wrong with the unattended runs, and that the site_health job
emails it to operators."""

import json
from datetime import timedelta

from pmo_agents.entitlements import grant_entitlement
from pmo_agents.worker import health
from pmo_agents.worker.jobs import build_catalog
from pmo_agents.worker.runner import JobSpec, Scope
from pmo_agents.worker.schedules import EveryInterval
from tests.fixtures.connector_fixtures import seed_org_connector
from tests.fixtures.portfolio_fixtures import seed_project
from tests.fixtures.worker_fixtures import T0
from webapp import queries as webapp_queries


def _run(conn, job, scope_key, org_id, status="succeeded", ago=timedelta(minutes=5), error=None, result=None):
    conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error, result) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
        (job, scope_key, org_id, status, T0 - ago, T0 - ago, error, json.dumps(result or {})),
    )


def _problems(conn, catalog=(), org_id=None):
    return [p.text for p in health.find_run_problems(conn, list(catalog), T0, org_id=org_id)]


def _org(conn, name="Acme"):
    return webapp_queries.create_org(conn, name)


def test_a_quiet_healthy_org_has_no_problems(pg_conn):
    org = _org(pg_conn)
    _run(pg_conn, "signal_scan", org, org)
    assert _problems(pg_conn, build_catalog()) == []


def test_three_failures_in_a_row_are_a_problem_until_a_run_succeeds(pg_conn):
    org = _org(pg_conn)
    project = seed_project(pg_conn, org, "Portal 2.0")
    for minutes in (90, 60):
        _run(pg_conn, "project_cycle", project, org, "failed", timedelta(minutes=minutes), "RuntimeError: x")
    assert _problems(pg_conn) == []

    _run(pg_conn, "project_cycle", project, org, "failed", timedelta(minutes=30), "TimeoutError: slow at 12:01")
    assert _problems(pg_conn) == [
        "The daily project cycle for Portal 2.0 at Acme has failed 3 times in a row (TimeoutError)."
    ]

    _run(pg_conn, "project_cycle", project, org, ago=timedelta(minutes=1))
    assert _problems(pg_conn) == []


def test_a_successful_run_with_a_failed_step_is_a_problem(pg_conn):
    org = _org(pg_conn)
    project = seed_project(pg_conn, org, "Portal 2.0")
    _run(pg_conn, "project_cycle", project, org, result={"status": "dispatched", "risk": "failed"})

    assert _problems(pg_conn) == ["The daily project cycle for Portal 2.0 at Acme finished, but its risk step failed."]


def test_an_org_at_its_ai_limit_is_a_problem(pg_conn):
    org = _org(pg_conn)
    for project in (seed_project(pg_conn, org, "A"), seed_project(pg_conn, org, "B")):
        _run(pg_conn, "project_cycle", project, org, result={"skipped": "llm_cap", "limit": 200})

    assert _problems(pg_conn) == [
        "Scheduled work for Acme is being skipped: the org reached its daily limit of 200 AI calls."
    ]


def test_work_that_should_run_but_has_not_succeeded_lately_is_stale(pg_conn):
    org = _org(pg_conn)
    grant_entitlement(pg_conn, org, "status")
    connector = seed_org_connector(pg_conn, org, seed_project(pg_conn, org, "Atlas"), "fake_ppm", "ppm")
    _run(pg_conn, "connector_sync", connector, org, ago=timedelta(hours=3))

    assert _problems(pg_conn, build_catalog()) == [
        "Syncing a connected tool for Acme (fake_ppm) hasn't succeeded in over 2 hours."
    ]

    webapp_queries.set_org_automation(pg_conn, org, False)   # no longer scheduled, so not stale
    assert _problems(pg_conn, build_catalog()) == []


def test_a_job_that_cannot_list_its_work_is_a_problem(pg_conn):
    def broken(conn):
        raise RuntimeError("bad query")

    spec = JobSpec("connector_sync", EveryInterval(timedelta(minutes=15)), broken, lambda *a: {})
    assert _problems(pg_conn, [spec]) == ["Syncing a connected tool can't find what to run (RuntimeError)."]


def test_a_requested_industry_check_left_waiting_is_a_problem(pg_conn):
    org = _org(pg_conn)
    pg_conn.execute(
        "INSERT INTO industry_watch_profiles (org_id, enabled, check_requested_at) VALUES (%s, true, %s)",
        (org, T0 - timedelta(minutes=20)),
    )
    assert _problems(pg_conn) == ["A requested industry check for Acme has waited over 10 minutes for the background worker."]


def test_an_owner_sees_only_their_own_org(pg_conn):
    acme, other = _org(pg_conn), _org(pg_conn, "Other")
    for org in (acme, other):
        _run(pg_conn, "portfolio_cycle", org, org, result={"comms": "failed"})

    assert _problems(pg_conn, org_id=acme) == ["The daily portfolio rollup for Acme finished, but its comms step failed."]


def test_an_org_over_its_monthly_budget_is_a_problem(pg_conn, monkeypatch):
    from pmo_agents.config import settings
    from pmo_agents.worker.limits import set_limits

    monkeypatch.setattr(settings, "llm_input_usd_per_million_tokens", 2.0)
    org = _org(pg_conn)
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
        "VALUES ('signal_scan', %s, %s, 'succeeded', now(), now(), %s::jsonb)",
        (org, org, json.dumps({"llm": {"calls": 1, "input_tokens": 10_000_000, "output_tokens": 0}})),   # $20
    )
    set_limits(pg_conn, org, monthly_budget_usd=50)
    assert _problems(pg_conn) == []

    set_limits(pg_conn, org, monthly_budget_usd=15)
    assert _problems(pg_conn) == ["AI use for Acme has reached its $15 monthly budget over the last 30 days, "
                                  "so its background AI work is stopped until the budget is raised."]


def test_a_zero_budget_is_not_a_problem(pg_conn):
    # Free and self-serve accounts get a $0 budget on purpose: their reading runs on the person's own
    # Claude, so there is no background AI to stop and nothing for an operator to act on.
    from pmo_agents.worker.limits import set_limits

    org = _org(pg_conn)
    pg_conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, result) "
        "VALUES ('signal_scan', %s, %s, 'succeeded', now(), now(), %s::jsonb)",
        (org, org, json.dumps({"llm": {"calls": 0, "input_tokens": 0, "output_tokens": 0}})),
    )
    set_limits(pg_conn, org, monthly_budget_usd=0)
    assert _problems(pg_conn) == []


def test_site_health_emails_run_problems(pg_conn, monkeypatch):
    from pmo_agents import site_health
    from pmo_agents.config import settings
    from tests.test_site_health import FakeSender

    monkeypatch.setattr(settings, "app_base_url", None)
    pg_conn.execute("INSERT INTO users (email, password_hash, is_operator) VALUES ('ops@example.com', 'x', true)")
    sender = FakeSender()

    result = site_health.check_and_alert(pg_conn, sender, extra_problems=["The daily digest for Acme has failed 3 times in a row (X)."])

    assert result["alerted"] and "The daily digest for Acme" in sender.sent[0][2]
    assert "needs attention" in sender.sent[0][2]


def test_a_broken_run_check_does_not_stop_the_site_check(pg_conn, monkeypatch):
    from pmo_agents.config import settings
    from pmo_agents.worker import jobs
    from pmo_agents.worker.runner import GLOBAL_SCOPE
    from tests.test_site_health import FakeSender

    def broken(*args, **kwargs):
        raise RuntimeError("bug")

    monkeypatch.setattr(jobs, "find_run_problems", broken)
    monkeypatch.setattr(settings, "app_base_url", None)
    ctx = jobs.JobContext(email_sender=FakeSender(), clock=lambda: T0)

    result = jobs._run_site_health(pg_conn, Scope(GLOBAL_SCOPE), ctx)

    assert result["problems"] == ["Ondatrace couldn't check how the background jobs are doing (RuntimeError)."]
