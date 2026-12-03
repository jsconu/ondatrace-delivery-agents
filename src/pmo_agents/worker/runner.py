"""The worker's scheduling core. `tick()` walks a catalog of jobs, and for each scope a job wants to
run against (an org, a connector, ...) decides whether it is due, claims it, runs it, and records
the outcome in job_runs.

Everything about one scope's run happens inside ONE database transaction, which is what makes the
guarantees below cheap:

- Mutual exclusion: the transaction takes a transaction-level advisory lock on (job, scope), so two
  overlapping ticks (or two worker instances) can never run the same scope at once, and the lock
  can never leak back into the connection pool -- Postgres drops it when the transaction ends.
- Failure isolation: the job body runs inside a nested transaction (a savepoint). If it raises,
  even with a database error that would normally poison the transaction, only the savepoint rolls
  back; the outer transaction is still usable to record the failure.
- Crash safety: only finished runs are recorded. A worker killed mid-run rolls back and leaves no
  trace, so the job is simply still due on the next tick.

A failed run counts toward the interval like a successful one, so a failing job is retried once
per interval rather than on every tick. The exception is a failure of the worker's own bookkeeping
(the database going away, job_runs missing): that is systemic rather than per-scope, is not
recorded, is reported once, and abandons the rest of the tick so it cannot repeat for every scope.

The cost of this design is that the transaction, with its pool connection and advisory lock, stays
open for the whole run, including any external calls. A slow vendor call holds it, and a crash
mid-run discards work already paid for (a signal scan's LLM calls, say), which is then redone on
the next tick. That is acceptable for Phase A's free and cheap jobs; committing per unit of work
belongs with the LLM-heavy jobs (BACKLOG.md, Phase B).

A job that has a write which must survive its own later failure (a refreshed OAuth token, say)
puts it in `JobSpec.prepare`. That runs in its own savepoint before the body, so when the body
fails and rolls back, the prepare writes are still committed with the failure record.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg
import sentry_sdk
from psycopg.types.json import Jsonb

from pmo_agents.config import settings
from pmo_agents.db import get_conn
from pmo_agents.worker.schedules import Schedule

log = logging.getLogger("pmo_agents.worker")

GLOBAL_SCOPE = "global"
_MAX_ERROR_LENGTH = 2000
# No single database statement in a job should take anywhere near this; one that does is stuck (a
# lock wait, a runaway query) and would otherwise hold up every job behind it.
STATEMENT_TIMEOUT = "5min"


@dataclass(frozen=True)
class Scope:
    """One unit of work a job runs against. `key` is what is scheduled and locked (with the job's
    name); `payload` carries whatever the job's run function needs to avoid re-querying;
    `timezone` is what calendar schedules ("daily at 08:00") are evaluated in."""

    key: str
    org_id: str | None = None
    payload: dict = field(default_factory=dict)
    timezone: str = "UTC"
    # Due on every tick regardless of the job's schedule: set by jobs whose eligibility already says
    # "now" (paid work inside an org's analysis window, analysis_window.py).
    always_due: bool = False


@dataclass(frozen=True)
class JobSpec:
    name: str
    schedule: Schedule
    # Which scopes the job could run against right now. This is where eligibility lives (e.g. only
    # orgs with the right entitlement) -- a scope that is not returned never gets a job_runs row.
    list_scopes: Callable[[psycopg.Connection], list[Scope]]
    run: Callable[[psycopg.Connection, Scope, Any], dict]
    # Runs before `run`, in its own savepoint whose writes are kept even if `run` later fails and
    # rolls back. Returning a dict finishes the job right there with that as its result (and skips
    # `run`); returning None carries on to `run`.
    prepare: Callable[[psycopg.Connection, Scope, Any], dict | None] | None = None
    # Some batch jobs return per-item failures after committing useful work. Report those as
    # failed without throwing inside the savepoint and rolling back successful items or usage.
    result_error: Callable[[dict], str | None] | None = None
    # list_scopes also takes the time (conn, now): for eligibility that depends on the clock, such
    # as an org's analysis window, so listing and running agree on what "now" is.
    clocked: bool = False
    # Retry less often while a scope keeps failing (see backoff_delay), so a source nobody has fixed yet doesn't fail,
    # report and alert every interval. Opt in per job; a single success restores the normal schedule.
    backs_off: bool = False

    def scopes(self, conn: psycopg.Connection, now: datetime) -> list[Scope]:
        return self.list_scopes(conn, now) if self.clocked else self.list_scopes(conn)


@dataclass(frozen=True)
class RunOutcome:
    job: str
    scope_key: str
    # succeeded | failed (the job raised) | not_due | locked (another session holds the scope) |
    # enumeration_failed (list_scopes raised) | error (the worker's own bookkeeping failed) |
    # would_run (a dry run found the scope due)
    status: str
    detail: str | None = None


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def advisory_key(job_name: str, scope_key: str) -> int:
    """A stable signed 64-bit key for pg_advisory_xact_lock, derived from (job, scope)."""
    digest = hashlib.sha256(f"{job_name}:{scope_key}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _try_lock(conn: psycopg.Connection, job_name: str, scope_key: str) -> bool:
    row = conn.execute(
        "SELECT pg_try_advisory_xact_lock(%s) AS locked", (advisory_key(job_name, scope_key),)
    ).fetchone()
    return bool(row["locked"])


# A scope that fails this many runs in a row starts waiting longer between tries: 30 minutes, then 1 hour, 2 hours, and
# never more than 4 hours, so one fixed in the meantime (a reconnect, a bot invited to a channel) recovers on its own.
BACKOFF_AFTER = 3
BACKOFF_BASE = timedelta(minutes=15)
BACKOFF_CAP = timedelta(hours=4)
_STREAK_WINDOW = 12


def backoff_delay(failures_in_a_row: int) -> timedelta | None:
    """How long to wait after the latest try, or None to follow the normal schedule."""
    if failures_in_a_row < BACKOFF_AFTER:
        return None
    return min(BACKOFF_CAP, BACKOFF_BASE * 2 ** (failures_in_a_row - BACKOFF_AFTER + 1))


def _in_backoff(conn: psycopg.Connection, spec: JobSpec, scope: Scope, now: datetime) -> bool:
    runs = conn.execute(
        "SELECT status, started_at FROM job_runs WHERE job_name = %s AND scope_key = %s "
        "ORDER BY started_at DESC LIMIT %s", (spec.name, scope.key, _STREAK_WINDOW),
    ).fetchall()
    streak = 0
    for run in runs:
        if run["status"] != "failed":
            break
        streak += 1
    delay = backoff_delay(streak)
    return delay is not None and now - runs[0]["started_at"] < delay


def _is_due(conn: psycopg.Connection, spec: JobSpec, scope: Scope, now: datetime) -> bool:
    row = conn.execute(
        "SELECT max(started_at) AS last_started FROM job_runs WHERE job_name = %s AND scope_key = %s",
        (spec.name, scope.key),
    ).fetchone()
    if not spec.schedule.is_due(now, row["last_started"], _zone(scope)):
        return False
    return not (spec.backs_off and _in_backoff(conn, spec, scope, now))


def _zone(scope: Scope) -> ZoneInfo:
    """The scope's timezone. An unknown name can only get into the database by hand (the operator
    commands validate it), and one org's bad value must not stop the worker for everyone else, so
    it falls back to UTC with a warning."""
    try:
        return ZoneInfo(scope.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("scope %s has unknown timezone %r; using UTC", scope.key, scope.timezone)
        return ZoneInfo("UTC")


def _record_run(
    conn: psycopg.Connection, spec: JobSpec, scope: Scope, status: str,
    started_at: datetime, finished_at: datetime, error: str | None = None, result: dict | None = None,
) -> None:
    conn.execute(
        "INSERT INTO job_runs (job_name, scope_key, org_id, status, started_at, finished_at, error, result) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            spec.name, scope.key, scope.org_id, status, started_at, finished_at, error,
            # default=str: a job result can carry dates or UUIDs, which plain json.dumps rejects.
            Jsonb(_serializable(result or {}), dumps=lambda obj: json.dumps(obj, default=str)),
        ),
    )


def _serializable(result: dict) -> dict:
    """A job's result is arbitrary output, and default=str cannot rescue everything (a dict keyed
    by UUIDs, say). A run that succeeded must not be lost, or worse abort the tick, because its
    result could not be stored, so fall back to a description of it."""
    try:
        json.dumps(result, default=str)
    except (TypeError, ValueError):
        return {"unserializable_result": repr(result)[:_MAX_ERROR_LENGTH]}
    return result


def _describe(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"[:_MAX_ERROR_LENGTH]


def batch_result_error(result: dict) -> str | None:
    """Count returned item errors while treating a deliberate AI-budget pause as expected."""
    errors = result.get("errors") or {}
    pause = result.get("ai_pause")
    failures = [str(error) for error in errors.values() if not pause or str(error) != pause]
    if not failures:
        return None
    if any("AI authentication failed (HTTP 401)" in error for error in failures):
        return "AI authentication failed (HTTP 401). Verify ANTHROPIC_API_KEY in this service."
    return f"Batch reported {len(failures)} item error(s); inspect the run result before retrying."


def _report(exc: BaseException, job_name: str, scope_key: str | None, org_id: str | None) -> None:
    """Sends a caught exception to Sentry, tagged so it is attributable. The worker catches every
    job failure itself (that is the isolation guarantee), so nothing here reaches Sentry's
    uncaught-exception hook and it has to be reported explicitly."""
    with sentry_sdk.new_scope() as scope:
        scope.set_tag("job", job_name)
        if scope_key is not None:
            scope.set_tag("scope_key", scope_key)
        if org_id is not None:
            scope.set_tag("org_id", org_id)
        sentry_sdk.capture_exception(exc)
    # Logged AFTER the capture on purpose: Sentry's logging integration would otherwise send the
    # same exception a second time, and its de-duplication keeps whichever arrives first -- which
    # must be the tagged one above.
    log.error("job=%s scope=%s failed: %s", job_name, scope_key, _describe(exc), exc_info=exc)


def _run_scope(
    spec: JobSpec, scope: Scope, ctx: Any,
    connection_factory: Callable[[], Any], clock: Callable[[], datetime], dry_run: bool = False,
) -> RunOutcome:
    try:
        with connection_factory() as conn, conn.transaction():
            if not _try_lock(conn, spec.name, scope.key):
                return RunOutcome(spec.name, scope.key, "locked")

            started_at = clock()
            if not scope.always_due and not _is_due(conn, spec, scope, started_at):
                return RunOutcome(spec.name, scope.key, "not_due")
            if dry_run:
                return RunOutcome(spec.name, scope.key, "would_run")
            # SET LOCAL: only this run's transaction, so it never leaks into the connection pool.
            conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT}'")

            # A real JobContext keeps meters in a fresh per-run view, so usage can be recorded even
            # when the job raises and its savepoint rolls back. Generic/test contexts pass through.
            prepare_context = getattr(ctx, "for_job_run", None)
            run_ctx = prepare_context() if callable(prepare_context) else ctx

            try:
                result = None
                if spec.prepare is not None:
                    with conn.transaction():  # released, not rolled back, if `run` later fails
                        result = spec.prepare(conn, scope, run_ctx)
                if result is None:
                    with conn.transaction():  # a savepoint: the job's own writes roll back as a unit
                        result = spec.run(conn, scope, run_ctx)
            except Exception as exc:  # noqa: BLE001 -- one scope's failure must never stop the tick
                if getattr(exc, "needs_person", False):
                    # Waiting on a person (e.g. invite the Slack bot): recorded as failed below, so
                    # Sources and Today say so, but not a crash, so not sent to Sentry every retry.
                    log.warning("job=%s scope=%s waiting on a person: %s", spec.name, scope.key, _describe(exc))
                else:
                    _report(exc, spec.name, scope.key, scope.org_id)
                failure_result = getattr(run_ctx, "failure_result", None)
                _record_run(conn, spec, scope, "failed", started_at, clock(), error=_describe(exc),
                            result=failure_result() if callable(failure_result) else None)
                return RunOutcome(spec.name, scope.key, "failed", _describe(exc))

            error = spec.result_error(result) if spec.result_error is not None else None
            if error:
                error = error[:_MAX_ERROR_LENGTH]
                _record_run(conn, spec, scope, "failed", started_at, clock(), error=error, result=result)
                _report(RuntimeError(error), spec.name, scope.key, scope.org_id)
                return RunOutcome(spec.name, scope.key, "failed", error)

            _record_run(conn, spec, scope, "succeeded", started_at, clock(), result=result)
            log.info("job=%s scope=%s succeeded", spec.name, scope.key)
            return RunOutcome(spec.name, scope.key, "succeeded")
    except Exception as exc:  # noqa: BLE001 -- e.g. the connection dropped or job_runs is missing
        _report(exc, spec.name, scope.key, scope.org_id)
        return RunOutcome(spec.name, scope.key, "error", _describe(exc))


def tick(
    catalog: list[JobSpec], ctx: Any,
    connection_factory: Callable[[], Any] = get_conn, clock: Callable[[], datetime] = _utcnow,
    dry_run: bool = False,
) -> list[RunOutcome]:
    """One pass over the catalog. Safe to call from any number of processes at once, and safe to
    call as often as you like: a job only runs when its schedule says it is due.

    With `dry_run`, nothing runs and nothing is written: scopes that are due are reported as
    "would_run", so an operator can see what a real tick would do before enabling it.

    `connection_factory` returns a context manager yielding a connection, and `clock` returns the
    current time -- both are parameters so tests can supply a rolled-back test connection and a
    controllable clock."""
    if not settings.worker_enabled:
        log.info("worker disabled (WORKER_ENABLED=false); skipping tick")
        return []

    outcomes: list[RunOutcome] = []
    for spec in catalog:
        try:
            with connection_factory() as conn:
                scopes = spec.scopes(conn, clock())
        except Exception as exc:  # noqa: BLE001 -- a broken job must not stop the other jobs
            _report(exc, spec.name, None, None)
            outcomes.append(RunOutcome(spec.name, "*", "enumeration_failed", _describe(exc)))
            continue

        for scope in scopes:
            outcome = _run_scope(spec, scope, ctx, connection_factory, clock, dry_run)
            outcomes.append(outcome)
            if outcome.status == "error":
                # The worker's own bookkeeping failed, which is systemic: carrying on would hit
                # the same failure for every remaining scope and report it each time.
                log.error("worker bookkeeping failed; abandoning the rest of this tick")
                return outcomes
    return outcomes
