"""Tests for the worker's scheduling core (pmo_agents/worker/runner.py), driven with a fake job
catalog and a controllable clock -- no real jobs, connectors, or LLM involved (see
test_worker_jobs.py for those).

`connection_factory` is a nullcontext around the shared pg_conn test connection, so every run's
`with conn.transaction()` becomes a savepoint inside the fixture's rolled-back transaction instead
of a real commit.
"""

import uuid
from contextlib import nullcontext
from datetime import date, timedelta

import psycopg
import pytest
from psycopg.rows import dict_row

from pmo_agents.config import settings
from pmo_agents.worker.runner import JobSpec, Scope, advisory_key, tick
from pmo_agents.worker.schedules import DailyAt, EveryInterval
from tests.fixtures.worker_fixtures import Clock, factory as _factory, open_test_transaction  # noqa: F401

INTERVAL = timedelta(minutes=15)


def _spec(scopes=None, run=None, name="test_job", interval=INTERVAL):
    """Returns (spec, calls) where calls records the scope key of every run."""
    scope_list = scopes if scopes is not None else [Scope("s1")]
    calls: list[str] = []

    def _run(conn, scope, ctx):
        calls.append(scope.key)
        return {"ran": scope.key}

    return JobSpec(name, EveryInterval(interval), lambda conn: scope_list, run or _run), calls


def _runs(pg_conn, name="test_job"):
    return pg_conn.execute(
        "SELECT scope_key, status, error, result, org_id FROM job_runs WHERE job_name = %s ORDER BY started_at, scope_key",
        (name,),
    ).fetchall()


def test_a_due_job_runs_and_records_a_succeeded_run(pg_conn):
    spec, calls = _spec()
    outcomes = tick([spec], None, _factory(pg_conn), Clock())

    assert [(o.job, o.scope_key, o.status) for o in outcomes] == [("test_job", "s1", "succeeded")]
    assert calls == ["s1"]
    (run,) = _runs(pg_conn)
    assert run["status"] == "succeeded"
    assert run["result"] == {"ran": "s1"}


def test_a_job_is_not_due_again_until_its_interval_has_passed(pg_conn):
    spec, calls = _spec()
    clock = Clock()

    tick([spec], None, _factory(pg_conn), clock)
    assert [o.status for o in tick([spec], None, _factory(pg_conn), clock)] == ["not_due"]

    clock.advance(minutes=14, seconds=59)
    assert [o.status for o in tick([spec], None, _factory(pg_conn), clock)] == ["not_due"]

    clock.advance(seconds=1)
    assert [o.status for o in tick([spec], None, _factory(pg_conn), clock)] == ["succeeded"]
    assert calls == ["s1", "s1"]


def test_each_scope_is_scheduled_independently(pg_conn):
    scopes = [Scope("s1")]
    spec, calls = _spec(scopes=scopes)
    clock = Clock()
    tick([spec], None, _factory(pg_conn), clock)

    scopes.append(Scope("s2"))  # a scope that appears later runs right away; s1 is still waiting
    clock.advance(minutes=1)
    outcomes = tick([spec], None, _factory(pg_conn), clock)

    assert {o.scope_key: o.status for o in outcomes} == {"s1": "not_due", "s2": "succeeded"}
    assert calls == ["s1", "s2"]


def test_a_failing_scope_is_recorded_and_reported_without_stopping_the_others(pg_conn, monkeypatch):
    reported = []
    monkeypatch.setattr("sentry_sdk.capture_exception", lambda exc: reported.append(exc))

    def run(conn, scope, ctx):
        if scope.key == "bad":
            raise ValueError("boom")
        return {"ran": scope.key}

    spec, _ = _spec(scopes=[Scope("bad"), Scope("good")], run=run)
    clock = Clock()
    outcomes = tick([spec], None, _factory(pg_conn), clock)

    assert {o.scope_key: o.status for o in outcomes} == {"bad": "failed", "good": "succeeded"}
    assert [str(exc) for exc in reported] == ["boom"]
    runs = {r["scope_key"]: r for r in _runs(pg_conn)}
    assert runs["bad"]["status"] == "failed"
    assert "ValueError: boom" in runs["bad"]["error"]

    # A failed run counts toward the interval, so a broken job is retried once per interval
    # rather than on every tick.
    outcomes = tick([spec], None, _factory(pg_conn), clock)
    assert {o.scope_key: o.status for o in outcomes} == {"bad": "not_due", "good": "not_due"}


def test_a_failure_waiting_on_a_person_is_recorded_but_not_reported(pg_conn, monkeypatch):
    from pmo_agents.connectors.errors import SlackApiError

    reported = []
    monkeypatch.setattr("sentry_sdk.capture_exception", lambda exc: reported.append(exc))

    def run(conn, scope, ctx):
        raise SlackApiError("not_in_channel")

    spec, _ = _spec(run=run)
    outcomes = tick([spec], None, _factory(pg_conn), Clock())
    assert [o.status for o in outcomes] == ["failed"]
    assert reported == []  # not a crash: someone has to invite the bot
    assert "not_in_channel" in _runs(pg_conn)[0]["error"]  # still shown as failing on Sources


def test_a_database_error_in_one_scope_does_not_poison_the_rest(pg_conn):
    """A failed SQL statement normally leaves the whole transaction unusable. The job body runs in
    a savepoint, so only that rolls back and the failure can still be recorded."""

    def run(conn, scope, ctx):
        if scope.key == "bad":
            conn.execute("SELECT * FROM a_table_that_does_not_exist")
        conn.execute("INSERT INTO orgs (name) VALUES (%s)", (f"created-by-{scope.key}",))
        return {}

    spec, _ = _spec(scopes=[Scope("bad"), Scope("good")], run=run)
    outcomes = tick([spec], None, _factory(pg_conn), Clock())

    assert {o.scope_key: o.status for o in outcomes} == {"bad": "failed", "good": "succeeded"}
    assert "UndefinedTable" in _runs(pg_conn)[0]["error"]
    created = {r["name"] for r in pg_conn.execute("SELECT name FROM orgs WHERE name LIKE 'created-by-%'").fetchall()}
    assert created == {"created-by-good"}


def test_a_failed_job_rolls_back_its_own_writes(pg_conn):
    def run(conn, scope, ctx):
        conn.execute("INSERT INTO orgs (name) VALUES ('half-done')")
        raise RuntimeError("failed after writing")

    spec, _ = _spec(run=run)
    tick([spec], None, _factory(pg_conn), Clock())

    assert pg_conn.execute("SELECT count(*) AS c FROM orgs WHERE name = 'half-done'").fetchone()["c"] == 0
    assert _runs(pg_conn)[0]["status"] == "failed"


def test_a_scope_held_by_another_session_is_skipped_then_runs_once_released(pg_conn):
    """The advisory lock is what stops two overlapping ticks (or two worker instances) running the
    same scope at once -- proven here with a genuine second database session, since a single
    connection can always re-acquire its own lock."""
    spec, calls = _spec()
    other = psycopg.connect(settings.test_database_url, row_factory=dict_row, autocommit=False)
    try:
        other.execute("SELECT pg_advisory_xact_lock(%s)", (advisory_key("test_job", "s1"),))

        assert [o.status for o in tick([spec], None, _factory(pg_conn), Clock())] == ["locked"]
        assert calls == []
        assert _runs(pg_conn) == []

        other.rollback()  # releases the transaction-level lock
        assert [o.status for o in tick([spec], None, _factory(pg_conn), Clock())] == ["succeeded"]
    finally:
        other.close()


def test_a_disabled_worker_runs_nothing(pg_conn, monkeypatch):
    monkeypatch.setattr(settings, "worker_enabled", False)
    spec, calls = _spec()

    assert tick([spec], None, _factory(pg_conn), Clock()) == []
    assert calls == []


def test_a_job_whose_scopes_cannot_be_listed_does_not_stop_the_other_jobs(pg_conn, monkeypatch):
    reported = []
    monkeypatch.setattr("sentry_sdk.capture_exception", lambda exc: reported.append(exc))

    def broken_scopes(conn):
        raise RuntimeError("cannot enumerate")

    broken = JobSpec("broken_job", EveryInterval(INTERVAL), broken_scopes, lambda conn, scope, ctx: {})
    healthy, calls = _spec(name="healthy_job")
    outcomes = tick([broken, healthy], None, _factory(pg_conn), Clock())

    assert [(o.job, o.status) for o in outcomes] == [
        ("broken_job", "enumeration_failed"), ("healthy_job", "succeeded"),
    ]
    assert calls == ["s1"]
    assert len(reported) == 1


def test_a_bookkeeping_failure_is_reported_once_and_abandons_the_tick(pg_conn, monkeypatch):
    """If the worker's own database work fails (a dropped connection, a missing job_runs table),
    that is systemic, not per-scope: it is reported once and the remaining scopes are not
    attempted, rather than failing and reporting for every one of them on every tick."""
    reported = []
    monkeypatch.setattr("sentry_sdk.capture_exception", lambda exc: reported.append(exc))

    calls_to_factory = {"n": 0}

    def flaky_factory():
        calls_to_factory["n"] += 1
        if calls_to_factory["n"] == 2:  # 1 is scope enumeration, 2 is the first scope's run
            raise ConnectionError("database went away")
        return nullcontext(pg_conn)

    spec, calls = _spec(scopes=[Scope("s1"), Scope("s2")])
    outcomes = tick([spec], None, flaky_factory, Clock())

    assert [(o.scope_key, o.status) for o in outcomes] == [("s1", "error")]
    assert calls == []
    assert len(reported) == 1


def test_a_write_in_prepare_survives_the_body_failing(pg_conn):
    """The reason `prepare` exists: work that must be kept (a refreshed OAuth token) is not undone
    when the job body then fails and rolls back."""

    def prepare(conn, scope, ctx):
        conn.execute("INSERT INTO orgs (name) VALUES ('kept-by-prepare')")

    def run(conn, scope, ctx):
        conn.execute("INSERT INTO orgs (name) VALUES ('undone-with-body')")
        raise RuntimeError("body failed")

    spec, _ = _spec(run=run)
    outcomes = tick([JobSpec(spec.name, spec.schedule, spec.list_scopes, run, prepare)], None, _factory(pg_conn), Clock())

    assert [o.status for o in outcomes] == ["failed"]
    names = {r["name"] for r in pg_conn.execute("SELECT name FROM orgs WHERE name IN ('kept-by-prepare', 'undone-with-body')").fetchall()}
    assert names == {"kept-by-prepare"}


def test_prepare_returning_a_result_finishes_the_job_without_running_the_body(pg_conn):
    spec, calls = _spec()
    finished_early = JobSpec(spec.name, spec.schedule, spec.list_scopes, spec.run, lambda conn, scope, ctx: {"early": True})

    assert [o.status for o in tick([finished_early], None, _factory(pg_conn), Clock())] == ["succeeded"]
    assert calls == []
    assert _runs(pg_conn)[0]["result"] == {"early": True}


def test_prepare_returning_none_carries_on_to_the_body(pg_conn):
    spec, calls = _spec()
    carries_on = JobSpec(spec.name, spec.schedule, spec.list_scopes, spec.run, lambda conn, scope, ctx: None)

    assert [o.status for o in tick([carries_on], None, _factory(pg_conn), Clock())] == ["succeeded"]
    assert calls == ["s1"]


def test_prepare_raising_fails_the_job_without_running_the_body(pg_conn):
    def prepare(conn, scope, ctx):
        raise ValueError("cannot prepare")

    spec, calls = _spec()
    broken = JobSpec(spec.name, spec.schedule, spec.list_scopes, spec.run, prepare)

    assert [o.status for o in tick([broken], None, _factory(pg_conn), Clock())] == ["failed"]
    assert calls == []
    assert "cannot prepare" in _runs(pg_conn)[0]["error"]


def test_a_result_containing_dates_and_uuids_is_recorded(pg_conn):
    """Plain json.dumps rejects dates and UUIDs, and job results are built from database rows."""
    the_uuid, the_date = uuid.uuid4(), date(2026, 9, 20)
    spec, _ = _spec(run=lambda conn, scope, ctx: {"id": the_uuid, "on": the_date})

    assert [o.status for o in tick([spec], None, _factory(pg_conn), Clock())] == ["succeeded"]
    assert _runs(pg_conn)[0]["result"] == {"id": str(the_uuid), "on": "2026-09-20"}


def test_an_org_scoped_run_records_its_org(pg_conn, org_id):
    spec, _ = _spec(scopes=[Scope("org-scope", org_id)])
    tick([spec], None, _factory(pg_conn), Clock())

    assert str(_runs(pg_conn)[0]["org_id"]) == org_id


def test_job_runs_status_is_constrained(pg_conn):
    with pytest.raises(psycopg.errors.CheckViolation):
        pg_conn.execute(
            "INSERT INTO job_runs (job_name, scope_key, status, started_at, finished_at) "
            "VALUES ('j', 's', 'running', now(), now())"
        )


def test_the_scopes_timezone_reaches_a_calendar_schedule(pg_conn):
    """The same clock times are due or not depending on the scope's timezone: 14:00 UTC is 08:00 in
    Denver (MDT), so the day's boundary has just arrived there but passed hours ago in UTC."""
    from datetime import datetime, timezone

    def run_once_then_probe(tz):
        spec = JobSpec("tz_job", DailyAt(8), lambda conn: [Scope("s", timezone=tz)], lambda conn, scope, ctx: {})
        clock = Clock(datetime(2026, 9, 20, 13, 0, tzinfo=timezone.utc))
        tick([spec], None, _factory(pg_conn), clock)  # first ever run
        clock.advance(hours=1)  # 14:00 UTC
        return tick([spec], None, _factory(pg_conn), clock)[0].status

    assert run_once_then_probe("America/Denver") == "succeeded"
    pg_conn.execute("DELETE FROM job_runs")
    assert run_once_then_probe("UTC") == "not_due"


def test_an_unknown_timezone_falls_back_to_utc_instead_of_stopping_the_worker(pg_conn):
    spec = JobSpec(
        "bad_tz_job", DailyAt(8), lambda conn: [Scope("s", timezone="Nowhere/Land")], lambda conn, scope, ctx: {},
    )

    assert [o.status for o in tick([spec], None, _factory(pg_conn), Clock())] == ["succeeded"]


def test_a_dry_run_reports_what_is_due_and_changes_nothing(pg_conn):
    scopes = [Scope("s1")]
    spec, calls = _spec(scopes=scopes)
    clock = Clock()
    tick([spec], None, _factory(pg_conn), clock)

    scopes.append(Scope("s2"))
    outcomes = tick([spec], None, _factory(pg_conn), clock, dry_run=True)

    assert {o.scope_key: o.status for o in outcomes} == {"s1": "not_due", "s2": "would_run"}
    assert calls == ["s1"]  # s2 was not run
    assert [r["scope_key"] for r in _runs(pg_conn)] == ["s1"]  # and nothing was recorded for it


def test_a_result_that_cannot_be_serialized_is_still_recorded(pg_conn):
    """A dict keyed by UUIDs defeats json.dumps even with default=str. The run succeeded, so it
    must not be lost (or abort the tick) over how its result was shaped."""
    spec, _ = _spec(run=lambda conn, scope, ctx: {uuid.uuid4(): "value"})

    assert [o.status for o in tick([spec], None, _factory(pg_conn), Clock())] == ["succeeded"]
    assert "unserializable_result" in _runs(pg_conn)[0]["result"]


def test_a_reported_batch_failure_keeps_successful_items_and_usage(pg_conn):
    from pmo_agents.worker.runner import batch_result_error

    def partial(conn, scope, ctx):
        conn.execute("INSERT INTO orgs (name) VALUES ('successful-batch-item')")
        return {"messages_scanned": 1, "errors": {"other": "AI authentication failed (HTTP 401)."},
                "llm": {"calls": 2, "input_tokens": 120, "output_tokens": 20}}

    original, _ = _spec(run=partial)
    spec = JobSpec(original.name, original.schedule, original.list_scopes, original.run,
                   result_error=batch_result_error)
    clock = Clock()
    assert [o.status for o in tick([spec], None, _factory(pg_conn), clock)] == ["failed"]
    row = _runs(pg_conn)[0]
    assert row["status"] == "failed" and "ANTHROPIC_API_KEY" in row["error"]
    assert row["result"]["llm"]["calls"] == 2
    assert pg_conn.execute("SELECT 1 FROM orgs WHERE name = 'successful-batch-item'").fetchone()
    assert [o.status for o in tick([spec], None, _factory(pg_conn), clock)] == ["not_due"]


# --- backoff for a scope that keeps failing -----------------------------------------------------------------------

def _failing_spec(backs_off=True, fail=lambda: True):
    calls = []

    def run(conn, scope, ctx):
        calls.append(1)
        if fail():
            raise RuntimeError("the source rejected the sign-in")
        return {"ok": True}

    return JobSpec("flaky_job", EveryInterval(INTERVAL), lambda conn: [Scope("s1")], run, backs_off=backs_off), calls


def _wait_until_it_runs(spec, pg_conn, clock, limit=400):
    """Minutes (in 1-minute steps) until the scope next runs."""
    for minute in range(1, limit):
        clock.advance(minutes=1)
        if tick([spec], None, _factory(pg_conn), clock)[0].status != "not_due":
            return minute
    return None


def test_the_wait_grows_with_each_failure_in_a_row_and_stops_at_four_hours():
    from pmo_agents.worker.runner import backoff_delay
    assert [backoff_delay(n) for n in (0, 1, 2)] == [None, None, None]
    assert [backoff_delay(n) for n in (3, 4, 5, 6, 20)] == [
        timedelta(minutes=30), timedelta(hours=1), timedelta(hours=2), timedelta(hours=4), timedelta(hours=4)]


def test_a_source_that_keeps_failing_is_tried_less_and_less_often(pg_conn, monkeypatch):
    monkeypatch.setattr("pmo_agents.worker.runner._report", lambda *a, **k: None)
    spec, calls = _failing_spec()
    clock = Clock()
    waits = []
    for _ in range(3):  # the first three failures follow the normal 15-minute rhythm
        tick([spec], None, _factory(pg_conn), clock)
        waits.append(_wait_until_it_runs(spec, pg_conn, clock))
    assert waits == [15, 15, 30]  # the third failure in a row is when the wait starts to grow
    assert [_wait_until_it_runs(spec, pg_conn, clock) for _ in range(3)] == [60, 120, 240]
    assert _wait_until_it_runs(spec, pg_conn, clock) == 240  # capped


def test_one_success_restores_the_normal_rhythm(pg_conn, monkeypatch):
    monkeypatch.setattr("pmo_agents.worker.runner._report", lambda *a, **k: None)
    broken = {"now": True}
    spec, calls = _failing_spec(fail=lambda: broken["now"])
    clock = Clock()
    tick([spec], None, _factory(pg_conn), clock)
    for _ in range(4):
        _wait_until_it_runs(spec, pg_conn, clock)
    broken["now"] = False  # someone fixed the source
    assert _wait_until_it_runs(spec, pg_conn, clock) is not None
    assert pg_conn.execute("SELECT status FROM job_runs WHERE job_name = 'flaky_job' ORDER BY started_at DESC LIMIT 1").fetchone()["status"] == "succeeded"
    broken["now"] = True
    assert _wait_until_it_runs(spec, pg_conn, clock) == 15  # a new failure starts from the beginning again


def test_jobs_that_did_not_opt_in_keep_their_schedule_however_often_they_fail(pg_conn, monkeypatch):
    monkeypatch.setattr("pmo_agents.worker.runner._report", lambda *a, **k: None)
    spec, calls = _failing_spec(backs_off=False)
    clock = Clock()
    tick([spec], None, _factory(pg_conn), clock)
    assert [_wait_until_it_runs(spec, pg_conn, clock) for _ in range(6)] == [15] * 6


def test_each_scope_backs_off_on_its_own(pg_conn, monkeypatch):
    monkeypatch.setattr("pmo_agents.worker.runner._report", lambda *a, **k: None)
    broken = {"s1": True}

    def run(conn, scope, ctx):
        if broken.get(scope.key, False):
            raise RuntimeError("rejected")
        return {}

    spec = JobSpec("two_scopes", EveryInterval(INTERVAL), lambda conn: [Scope("s1"), Scope("s2")], run, backs_off=True)
    clock = Clock()
    for _ in range(6):
        tick([spec], None, _factory(pg_conn), clock)
        clock.advance(minutes=15)
    runs = pg_conn.execute("SELECT scope_key, count(*) n FROM job_runs WHERE job_name = 'two_scopes' GROUP BY 1").fetchall()
    counts = {r["scope_key"]: r["n"] for r in runs}
    assert counts["s2"] == 6 and counts["s1"] < counts["s2"]


# Started by a person ("sync now") or finishing a page already begun: never held back.
_ON_DEMAND = ("connector_sync_triggered", "email_continue", "meeting_transcript_continue", "meeting_platform_continue")


def test_scheduled_source_checks_back_off_and_on_demand_ones_do_not():
    from pmo_agents.worker.jobs import build_catalog
    by_name = {spec.name: spec for spec in build_catalog()}
    for name in ("connector_sync", "email_pull", "calendar_pull", "meeting_transcript_sync", "meeting_platform_sync"):
        assert by_name[name].backs_off is True, name
    for name in _ON_DEMAND:
        assert by_name[name].backs_off is False, name


def test_source_health_only_says_retrying_less_often_for_checks_that_really_do():
    """mcp_source_health tells assistants a source failing BACKOFF_AFTER times in a row is retried less often, for every
    job source_freshness reads. That must stay true of the worker (it was false for mail and calendar until REL-01)."""
    from pmo_agents.source_freshness import SYNC_JOBS
    from pmo_agents.worker.jobs import build_catalog
    by_name = {spec.name: spec for spec in build_catalog()}
    scheduled = [name for name in SYNC_JOBS if name not in _ON_DEMAND]
    assert scheduled, SYNC_JOBS
    assert all(by_name[name].backs_off for name in scheduled), scheduled
