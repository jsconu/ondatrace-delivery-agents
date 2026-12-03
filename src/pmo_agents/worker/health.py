"""Are the unattended runs actually working? Sentry hears about a job that crashes, and Sentry Crons
about a worker that stops ticking. Neither notices the quieter failures this module looks for in
job_runs:

- a job that keeps failing for the same scope (each failure is reported, but a run of them is the
  thing a person needs to act on);
- a run recorded as succeeded with a step inside it that failed (the project cycle catches a failed
  status or risk step and carries on, so the run itself looks fine);
- an org that hit its daily AI call limit, so scheduled work is being skipped;
- work that should be running and isn't: a scope the job would run against right now whose last
  success is far older than its schedule allows (this also catches a job whose scope listing raises,
  which never reaches job_runs at all);
- a "Check now" for industry watch that the worker hasn't picked up;
- an org whose AI use over the last 30 days cost more than its monthly budget (worker/limits.py);
  a $0 budget is skipped, since that's how free accounts are set up rather than a budget running out.

Each problem is one plain sentence that stays the same while the problem lasts, because the
site_health job emails operators when a sentence first appears and again when they all clear, and
compares sentences to tell the two apart. The Owner's Automation page shows their own org's.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

import psycopg

from pmo_agents import llm_usage
from pmo_agents.worker.limits import BUDGET_DAYS, monthly_budget_usd
from pmo_agents.worker.runner import JobSpec

# Consecutive failures of one job for one scope before it's a problem. One failure is usually a
# vendor blip that the next run fixes.
FAILURES_IN_A_ROW = 3
# Only recent runs count, so a scope that stopped being scheduled stops being reported.
RECENT = timedelta(days=3)
LLM_CAP_WINDOW = timedelta(hours=24)
REQUESTED_CHECK_WAIT = timedelta(minutes=10)

# How long after its last success a job is overdue, for the jobs whose silence matters. A little
# over two of its own intervals, so one failed or slow run is not a problem.
STALE_AFTER = {
    "support_escalations": timedelta(minutes=15),
    "connector_sync": timedelta(hours=2),
    "calendar_pull": timedelta(hours=3),
    "email_pull": timedelta(hours=3),
    "signal_scan": timedelta(hours=3),
    "meeting_transcript_sync": timedelta(hours=2),
    "meeting_platform_sync": timedelta(hours=2),
    "project_cycle": timedelta(hours=26),
    "portfolio_cycle": timedelta(hours=26),
    "digest_daily": timedelta(hours=26),
    "industry_watch": timedelta(days=8),
}

JOB_LABELS = {
    "support_escalations": "Escalating unanswered support cases",
    "connector_sync": "Syncing a connected tool",
    "connector_sync_triggered": "Syncing a connected tool",
    "calendar_pull": "Reading a calendar",
    "email_pull": "Reading an inbox",
    "email_continue": "Reading an inbox",
    "signal_scan": "Sorting new messages into projects",
    "meeting_transcript_sync": "Fetching meeting transcripts",
    "meeting_transcript_continue": "Fetching meeting transcripts",
    "meeting_platform_sync": "Fetching Zoom, Webex and Google Meet transcripts",
    "meeting_platform_continue": "Fetching Zoom, Webex and Google Meet transcripts",
    "meeting_process": "Reading meeting transcripts",
    "follow_up_due": "Follow-up reminders",
    "project_cycle": "The daily project cycle",
    "portfolio_cycle": "The daily portfolio rollup",
    "industry_watch": "The weekly industry check",
    "industry_watch_requested": "A requested industry check",
    "digest_daily": "The daily digest",
    "digest_weekly": "The weekly digest",
    "digest_monthly": "The monthly digest",
}


@dataclass(frozen=True)
class RunProblem:
    org_id: str | None
    text: str


def _label(job_name: str) -> str:
    return JOB_LABELS.get(job_name, job_name)


def _error_kind(error: str | None) -> str:
    """The exception's type, not its message: messages carry ids and times that change from run to
    run, and the problem's sentence has to stay the same while the problem lasts."""
    return (error or "unknown error").split(":", 1)[0].strip()[:80]


class _Names:
    """Plain names for orgs, projects and connectors, looked up once each."""

    def __init__(self, conn: psycopg.Connection):
        self._conn = conn
        self._cache: dict[tuple[str, str], str] = {}

    def _lookup(self, table: str, column: str, key: str) -> str:
        if (table, key) not in self._cache:
            row = self._conn.execute(
                f"SELECT {column} AS name FROM {table} WHERE id::text = %s", (key,)  # noqa: S608 -- fixed names
            ).fetchone()
            self._cache[(table, key)] = (row["name"] if row else None) or key
        return self._cache[(table, key)]

    def org(self, org_id: str) -> str:
        """ "for Acme" """
        return f" for {self._lookup('orgs', 'name', org_id)}"

    def where(self, job_name: str, scope_key: str, org_id: str | None) -> str:
        """ "for Acme (Jira)", "for Portal 2.0 at Acme", or "" for a global job."""
        if org_id is None:
            return ""
        org = self._lookup("orgs", "name", org_id)
        if job_name.startswith("connector_sync"):
            return f" for {org} ({self._lookup('org_connectors', 'connector_type', scope_key)})"
        if job_name == "project_cycle":
            return f" for {self._lookup('projects', 'project_name', scope_key)} at {org}"
        return f" for {org}"


def _repeated_failures(conn, names: _Names, now: datetime) -> list[RunProblem]:
    rows = conn.execute(
        "SELECT job_name, scope_key, org_id, error FROM ("
        "  SELECT job_name, scope_key, org_id::text AS org_id, status, error, "
        "         row_number() OVER (PARTITION BY job_name, scope_key ORDER BY started_at DESC) AS n, "
        "         count(*) FILTER (WHERE status = 'failed') "
        "           OVER (PARTITION BY job_name, scope_key ORDER BY started_at DESC "
        "                 ROWS BETWEEN CURRENT ROW AND %s FOLLOWING) AS failed_run "
        "  FROM job_runs WHERE started_at > %s"
        ") r WHERE n = 1 AND failed_run = %s ORDER BY job_name, scope_key",
        (FAILURES_IN_A_ROW - 1, now - RECENT, FAILURES_IN_A_ROW),
    ).fetchall()
    return [
        RunProblem(
            r["org_id"],
            f"{_label(r['job_name'])}{names.where(r['job_name'], r['scope_key'], r['org_id'])} has failed "
            f"{FAILURES_IN_A_ROW} times in a row ({_error_kind(r['error'])}).",
        )
        for r in rows
    ]


def _latest_runs(conn, now: datetime, since: timedelta) -> list[dict]:
    return conn.execute(
        "SELECT DISTINCT ON (job_name, scope_key) job_name, scope_key, org_id::text AS org_id, status, result "
        "FROM job_runs WHERE started_at > %s ORDER BY job_name, scope_key, started_at DESC",
        (now - since,),
    ).fetchall()


def _failed_steps(latest: list[dict], names: _Names) -> list[RunProblem]:
    """The latest run of each scope that succeeded with a step recorded as failed, e.g. a project
    cycle's {"status": "dispatched", "risk": "failed"}."""
    problems = []
    for r in latest:
        if r["status"] != "succeeded" or not isinstance(r["result"], dict):
            continue
        failed = sorted(k for k, v in r["result"].items() if v == "failed")
        if failed:
            problems.append(RunProblem(
                r["org_id"],
                f"{_label(r['job_name'])}{names.where(r['job_name'], r['scope_key'], r['org_id'])} finished, "
                f"but its {', '.join(failed)} step{'s' if len(failed) > 1 else ''} failed.",
            ))
    return problems


def _llm_cap(latest: list[dict], names: _Names) -> list[RunProblem]:
    limits: dict[str, object] = {}
    for r in latest:
        result = r["result"] if isinstance(r["result"], dict) else {}
        if r["org_id"] and result.get("skipped") == "llm_cap":
            limits.setdefault(r["org_id"], result.get("limit"))
    # Over budget is reported by _over_budget, once per org, not again for every held-back run.
    return [
        RunProblem(
            org_id,
            f"Scheduled work{names.org(org_id)} is being skipped: the org reached its daily limit "
            f"of {limit} AI calls.",
        )
        for org_id, limit in sorted(limits.items())
    ]


def _stale(conn, catalog: list[JobSpec], names: _Names, now: datetime) -> list[RunProblem]:
    problems = []
    for spec in catalog:
        threshold = STALE_AFTER.get(spec.name)
        if threshold is None:
            continue
        try:
            with conn.transaction():
                scopes = spec.scopes(conn, now)
        except Exception as exc:  # noqa: BLE001 -- the failure is the finding
            problems.append(RunProblem(None, f"{_label(spec.name)} can't find what to run ({type(exc).__name__})."))
            continue
        if not scopes:
            continue
        last_success = {
            r["scope_key"]: r["started"]
            for r in conn.execute(
                "SELECT scope_key, max(started_at) AS started FROM job_runs "
                "WHERE job_name = %s AND status = 'succeeded' AND scope_key = ANY(%s) GROUP BY scope_key",
                (spec.name, [s.key for s in scopes]),
            ).fetchall()
        }
        for scope in scopes:
            started = last_success.get(scope.key)
            # A scope with no success yet is new (it runs on the next tick) or failing, which
            # _repeated_failures reports.
            if started is not None and now - started > threshold:
                problems.append(RunProblem(
                    scope.org_id,
                    f"{_label(spec.name)}{names.where(spec.name, scope.key, scope.org_id)} hasn't succeeded "
                    f"in over {_duration(threshold)}.",
                ))
    return problems


def _waiting_requested_checks(conn, names: _Names, now: datetime) -> list[RunProblem]:
    rows = conn.execute(
        "SELECT org_id::text AS org_id FROM industry_watch_profiles "
        "WHERE enabled AND check_requested_at < %s ORDER BY org_id",
        (now - REQUESTED_CHECK_WAIT,),
    ).fetchall()
    return [
        RunProblem(
            r["org_id"],
            f"{_label('industry_watch_requested')}{names.org(r['org_id'])} has waited over "
            f"{_duration(REQUESTED_CHECK_WAIT)} for the background worker.",
        )
        for r in rows
    ]


def _over_budget(conn, names: _Names) -> list[RunProblem]:
    problems = []
    for usage in llm_usage.usage_by_org(conn, days=BUDGET_DAYS):
        budget = monthly_budget_usd(conn, usage["org_id"])
        # A $0 budget is a plan choice, not a spent budget: free and self-serve accounts run on the
        # person's own Claude and get no background AI at all, so there's nothing to raise.
        if budget is not None and budget > 0 and usage["cost_usd"] >= budget:
            problems.append(RunProblem(
                usage["org_id"],
                f"AI use{names.org(usage['org_id'])} has reached its ${budget:,.0f} monthly budget over the "
                f"last {BUDGET_DAYS} days, so its background AI work is stopped until the budget is raised.",
            ))
    return problems


def _duration(delta: timedelta) -> str:
    hours = delta.total_seconds() / 3600
    if hours < 1:
        return f"{int(delta.total_seconds() // 60)} minutes"
    if hours < 48:
        return f"{int(hours)} hours"
    return f"{int(hours // 24)} days"


def find_run_problems(
    conn: psycopg.Connection, catalog: list[JobSpec], now: datetime, org_id: str | None = None,
) -> list[RunProblem]:
    """Every problem across all orgs, or only one org's when `org_id` is given."""
    names = _Names(conn)
    latest = _latest_runs(conn, now, LLM_CAP_WINDOW)
    problems = [
        *_repeated_failures(conn, names, now),
        *_failed_steps(latest, names),
        *_llm_cap(latest, names),
        *_stale(conn, catalog, names, now),
        *_waiting_requested_checks(conn, names, now),
        *_over_budget(conn, names),
    ]
    if org_id is not None:
        problems = [p for p in problems if p.org_id == org_id]
    return problems
