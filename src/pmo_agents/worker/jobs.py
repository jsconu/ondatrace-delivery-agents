"""What the worker runs: the free and cheap jobs (Phase A and B1) and, since B2 and B3, the daily
project cycle, the org portfolio cycle and the digests, all change-gated so that nothing which has
not changed costs an LLM call (see BACKLOG.md).

Each job is a JobSpec: when it is due, which scopes it applies to right now (this is where
eligibility lives), and the function that runs one scope. The run functions are thin: they call
the same entry points the CLIs and buttons already use, so a scheduled run and a manual run
cannot drift apart.

Every org-scoped job only touches orgs that have automation switched on (orgs.automation_enabled);
new orgs are on, and orgs that existed before it was introduced were switched off so that nothing
starts spending until an operator opts them in.

The paid jobs (signal scan, meeting processing, project and portfolio cycles, portfolio reasoning)
also respect the org's analysis mode (analysis_window.py). In daily mode they run only inside an
analysis window -- draining what's waiting on every tick, reasoning once the backlog is read -- and
not at all outside one. In continuous mode they run on their own schedules.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import psycopg
import sentry_sdk

from pmo_agents.calendar_sync.errors import CalendarAuthError
from pmo_agents.calendar_sync.google_client import GoogleCalendarClient
from pmo_agents.calendar_sync.microsoft_client import MicrosoftCalendarClient
from pmo_agents.calendar_sync.tools import fetch_connection as fetch_calendar_connection
from pmo_agents.calendar_sync.tools import get_valid_access_token as get_calendar_access_token
from pmo_agents.calendar_sync.tools import pull_calendar_events_as_signal, pull_microsoft_transcripts
from pmo_agents.connectors.sync import sync_comms_messages, sync_ppm_tasks, sync_signal_messages
from pmo_agents.connectors.tools import clear_connector_sync_pending
from pmo_agents.email_sync.gmail_client import GmailClient
from pmo_agents.email_sync.outlook_client import OutlookClient
from pmo_agents.email_sync.tools import pull_emails_as_signal
from pmo_agents.follow_ups import fetch_due_follow_ups
from pmo_agents.llm_client import CountingLLMClient
from pmo_agents.llm_router import default_client
from pmo_agents.maintenance import cleanup_rate_limit_attempts, enforce_grace_period, prune_job_runs
from pmo_agents.site_health import check_and_alert
from pmo_agents.meeting_agent.agent import process_meetings
from pmo_agents.meeting_agent.tools import MAX_PROCESS_ATTEMPTS as MAX_MEETING_ATTEMPTS
from pmo_agents.digest.agent import run_digest_generation
from pmo_agents.orchestrator_agent.agent import CycleGate, run_portfolio_comms_cadence, run_project_cycle
from pmo_agents.portfolio_agent.agent import run_portfolio_rollup
from pmo_agents.portfolio_intelligence.contradictions import (
    detect_proposal_contradictions,
    promote_open_contradictions_to_attention,
)
from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
from pmo_agents.notifications.attention_alerts import send_attention_alerts
from pmo_agents.project_signal_agent.agent import scan_inbox_for_project_signals
from pmo_agents.project_signal_agent.tools import MAX_SCAN_ATTEMPTS
from pmo_agents.worker.health import find_run_problems
from pmo_agents.worker.limits import llm_call_allowance, skipped_for_limit
from pmo_agents.worker.runner import GLOBAL_SCOPE, JobSpec, Scope, batch_result_error
from pmo_agents import analysis_window, jira_import, pilot_setup, portfolio_reasoning, today_scan, slack_sources
from pmo_agents.industry_watch import tools as industry_tools
from pmo_agents.industry_watch.agent import run_industry_watch
from pmo_agents.worker.schedules import DailyAt, EveryInterval, MonthlyAt, WeeklyAt

CONNECTOR_SYNC_SCHEDULE = EveryInterval(timedelta(minutes=15))
# Phase D: how quickly an event-triggered sync is picked up, bounded below by the worker's own
# tick cadence (~60s in production) -- shorter than this buys nothing, since nothing runs between
# ticks anyway.
CONNECTOR_SYNC_TRIGGERED_SCHEDULE = EveryInterval(timedelta(seconds=30))
INBOX_PULL_SCHEDULE = EveryInterval(timedelta(minutes=30))
SIGNAL_SCAN_SCHEDULE = EveryInterval(timedelta(minutes=30))
FOLLOW_UP_DUE_SCHEDULE = EveryInterval(timedelta(minutes=15))
MAINTENANCE_SCHEDULE = EveryInterval(timedelta(days=1))
SITE_HEALTH_SCHEDULE = EveryInterval(timedelta(minutes=5))
MEETING_TRANSCRIPT_SYNC_SCHEDULE = EveryInterval(timedelta(minutes=15))
MEETING_PROCESS_SCHEDULE = EveryInterval(timedelta(minutes=15))
MEETING_BATCH = 5
PROJECT_CYCLE_SCHEDULE = DailyAt(8)  # 08:00 in the org's own timezone
PORTFOLIO_CYCLE_SCHEDULE = DailyAt(8)  # same time; the catalog order runs it after the project cycles
INDUSTRY_WATCH_SCHEDULE = WeeklyAt(0, 7)  # Monday 07:00, before the 08:00 cycles and digests
JIRA_SITE_DISCOVERY_SCHEDULE = DailyAt(7)  # before the 08:00 cycles, so Today asks about it that morning
PORTFOLIO_REASONING_SCHEDULE = EveryInterval(today_scan.INTERVAL)  # alongside Today's scan
TODAY_SCAN_SCHEDULE = EveryInterval(today_scan.INTERVAL)
# Opening and closing analysis windows: their scopes are listed only when there's something to do,
# and are due on every tick then (Scope.always_due), so this interval never actually gates them.
ANALYSIS_WINDOW_SCHEDULE = EveryInterval(timedelta(seconds=30))  # Today says "scans every 30 minutes"
DIGEST_SCHEDULES = {
    "daily": DailyAt(8),
    "weekly": WeeklyAt(0, 8),  # Monday
    "monthly": MonthlyAt(1, 8),  # the 1st
}

# The most inbox messages one signal scan considers. Exact prior classifications can now be reused
# at zero model cost, so the paid-call allowance is enforced separately inside the scan.
SIGNAL_SCAN_BATCH = 50


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class JobContext:
    """What jobs use that is not the database: the external clients and the clock, injected so
    tests never touch a real vendor API. A None llm_client means jobs build a real Claude client."""

    llm_client: Any | None = None
    calendar_clients: dict[str, Any] = field(default_factory=dict)
    email_clients: dict[str, Any] = field(default_factory=dict)
    # Zoom, Webex and Google Meet transcript readers by provider (pmo_agents/meeting_platforms).
    meeting_platform_clients: dict[str, Any] = field(default_factory=dict)
    email_sender: Any | None = None  # None means the real SMTP sender (a no-op when SMTP is not configured)
    clock: Callable[[], datetime] = _utcnow
    _run_meters: list[CountingLLMClient] | None = field(default=None, repr=False, compare=False)

    def for_job_run(self) -> "JobContext":
        """Isolate meter references per scope; no provider client is built for a no-AI job."""
        return replace(self, _run_meters=[])

    def llm_meter(self) -> CountingLLMClient:
        """A fresh counting wrapper around the LLM client, for one run to spend through."""
        meter = CountingLLMClient(self.llm_client if self.llm_client is not None else default_client()).with_stage("unattributed")
        if self._run_meters is not None:
            self._run_meters.append(meter)
        return meter

    def failure_result(self) -> dict:
        """Known usage survives the job savepoint rolling back, without retaining request text."""
        if not self._run_meters:
            return {}
        totals = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "web_searches": 0,
                  "cache_read_tokens": 0, "cache_write_tokens": 0, "by_stage": {}}
        for meter in self._run_meters:
            usage = meter.usage
            for key in ("calls", "input_tokens", "output_tokens", "web_searches", "cache_read_tokens", "cache_write_tokens"):
                totals[key] += usage.get(key, 0)
            for stage, counts in usage["by_stage"].items():
                bucket = totals["by_stage"].setdefault(stage, {key: 0 for key in counts})
                for key, value in counts.items():
                    bucket[key] += value
        return {"llm": totals}


def default_context() -> JobContext:
    from pmo_agents.meeting_platforms.google_meet import GoogleMeetClient
    from pmo_agents.meeting_platforms.webex import WebexClient
    from pmo_agents.meeting_platforms.zoom import ZoomClient
    return JobContext(
        calendar_clients={"google": GoogleCalendarClient(), "microsoft": MicrosoftCalendarClient()},
        email_clients={"google": GmailClient(), "microsoft": OutlookClient()},
        meeting_platform_clients={"zoom": ZoomClient(), "webex": WebexClient(), "google_meet": GoogleMeetClient()},
    )


# --- connector sync -------------------------------------------------------------------------

_CONNECTOR_SYNC_BY_CATEGORY = {
    "ppm": sync_ppm_tasks, "comms": sync_comms_messages, "signal": sync_signal_messages,
}


def _selected_reads(conn, scopes: list[Scope], source_type: Callable[[Scope], str]) -> list[Scope]:
    """Leave unchosen sources out of the scheduler; entry points recheck before provider I/O.
    Reuse the answer within one enumeration so several projects on a site don't repeat reads."""
    allowed, selected = {}, []
    for scope in scopes:
        key = (scope.org_id, source_type(scope))
        if key not in allowed:
            allowed[key] = pilot_setup.read_allowed(conn, *key)
        if allowed[key]:
            selected.append(scope)
    return selected


def _connector_sync_scopes(conn: psycopg.Connection) -> list[Scope]:
    """Every enabled connector of a category this job can sync, whose org has automation on and is
    entitled to something. A signal connector feeds the project-signal inbox, which is worthless
    without that specific entitlement, so it needs it. Restricting to known categories means a
    category added later is simply not scheduled until it is given a sync function, rather than
    failing every interval.

    _triggered_connector_sync_scopes (below) repeats this exact eligibility clause against a
    different FROM/JOIN (pending_connector_syncs, not a plain scan of org_connectors) -- kept as
    two plain, independently-readable SQL statements rather than one shared fragment-builder, but
    a change to what "eligible" means belongs in BOTH."""
    rows = conn.execute(
        "SELECT oc.id, oc.org_id, oc.category, oc.connector_type, o.timezone "
        "FROM org_connectors oc JOIN orgs o ON o.id = oc.org_id "
        "WHERE oc.enabled AND o.automation_enabled AND EXISTS ("
        "  SELECT 1 FROM org_entitlements e WHERE e.org_id = oc.org_id AND e.enabled "
        "  AND (oc.category <> 'signal' OR e.agent_name = 'project_signals')"
        ") AND oc.category = ANY(%s) ORDER BY oc.created_at",
        (list(_CONNECTOR_SYNC_BY_CATEGORY),),
    ).fetchall()
    return _selected_reads(conn, [
        Scope(
            str(r["id"]), str(r["org_id"]),
            {"category": r["category"], "connector_type": r["connector_type"]}, r["timezone"],
        )
        for r in rows
    ], lambda s: s.payload["connector_type"])


def _run_connector_sync(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    return _CONNECTOR_SYNC_BY_CATEGORY[scope.payload["category"]](conn, scope.org_id, scope.key)


def _slack_discovery_scopes(conn: psycopg.Connection) -> list[Scope]:
    rows = conn.execute(
        "SELECT DISTINCT o.id, o.timezone FROM orgs o JOIN org_connectors oc ON oc.org_id = o.id "
        "WHERE o.automation_enabled AND oc.connector_type = 'slack_signal' AND oc.project_id IS NULL",
    ).fetchall()
    return _selected_reads(conn, [Scope(str(r["id"]), str(r["id"]), timezone=r["timezone"]) for r in rows],
                           lambda s: "slack_signal")


def _run_slack_discovery(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    return slack_sources.refresh(conn, scope.org_id)


def _triggered_connector_sync_scopes(conn: psycopg.Connection) -> list[Scope]:
    """Connectors an inbound Slack event (webapp/routes/slack_events.py, Phase D) has marked as due
    for an out-of-cycle sync -- the same eligibility clause as _connector_sync_scopes above
    (enabled, automation on, entitled), so pausing automation or disabling a connector also stops
    it being event-triggered. See that function's own docstring for why this is a second copy of
    the clause rather than a shared fragment.

    A connector disabled or de-entitled after being marked pending is simply not returned here; its
    stale pending_connector_syncs row is left in place -- a documented, accepted, negligible
    leftover (BACKLOG.md), never re-triggering anything since it never matches this query again."""
    rows = conn.execute(
        "SELECT oc.id, oc.org_id, oc.category, oc.connector_type, o.timezone "
        "FROM pending_connector_syncs pcs "
        "JOIN org_connectors oc ON oc.id = pcs.org_connector_id "
        "JOIN orgs o ON o.id = oc.org_id "
        "WHERE oc.enabled AND o.automation_enabled AND EXISTS ("
        "  SELECT 1 FROM org_entitlements e WHERE e.org_id = oc.org_id AND e.enabled "
        "  AND (oc.category <> 'signal' OR e.agent_name = 'project_signals')"
        ") AND oc.category = ANY(%s) ORDER BY pcs.requested_at",
        (list(_CONNECTOR_SYNC_BY_CATEGORY),),
    ).fetchall()
    return _selected_reads(conn, [
        Scope(
            str(r["id"]), str(r["org_id"]),
            {"category": r["category"], "connector_type": r["connector_type"]}, r["timezone"],
        )
        for r in rows
    ], lambda s: s.payload["connector_type"])


def _run_triggered_connector_sync(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    """Runs the exact same sync as the regular poller, then clears the pending marker -- only on
    success: if the sync raises, this line never runs, the savepoint that would have cleared it
    rolls back with everything else, and the connector stays pending for the next tick to retry."""
    result = _run_connector_sync(conn, scope, ctx)
    # A successful native batch can still have pages outstanding. Keep it pending until the
    # provider scan completes; legacy syncs without this field retain their full-read behavior.
    if result.get('sync_complete', True):
        clear_connector_sync_pending(conn, scope.key)
    return result


# --- calendar and email pulls ---------------------------------------------------------------

def _inbox_pull_scopes(conn: psycopg.Connection, table: str) -> list[Scope]:
    """A personal connection belongs to a user, not an org, so pulling it needs an org to file the
    messages under. Someone in exactly one org is pulled into it (every normal account: signup
    creates one org). Someone in several is pulled only into the org they chose for that connection
    (pmo_agents/personal_source_orgs.py) -- this job never guesses. `table` is always a module
    constant, never input."""
    from pmo_agents.personal_source_orgs import ELIGIBLE_ORG_SQL
    kind = "calendar" if table == "user_calendar_connections" else "email"
    rows = conn.execute(
        f"SELECT c.id, c.provider, c.user_id, uo.org_id, o.timezone FROM {table} c "
        "JOIN user_orgs uo ON uo.user_id = c.user_id JOIN orgs o ON o.id = uo.org_id "
        "WHERE o.automation_enabled AND " + ELIGIBLE_ORG_SQL + " "
        "AND EXISTS (SELECT 1 FROM org_entitlements e WHERE e.org_id = uo.org_id AND e.enabled "
        "            AND e.agent_name = 'project_signals') "
        "ORDER BY c.created_at", (kind,)
    ).fetchall()
    return _selected_reads(conn, [
        Scope(
            str(r["id"]), str(r["org_id"]), {"provider": r["provider"], "user_id": str(r["user_id"])},
            r["timezone"],
        )
        for r in rows
    ], lambda s: pilot_setup.personal_type(s.payload['provider'], kind))


def _calendar_pull_scopes(conn: psycopg.Connection) -> list[Scope]:
    return _inbox_pull_scopes(conn, "user_calendar_connections")


def _email_pull_scopes(conn: psycopg.Connection) -> list[Scope]:
    return _inbox_pull_scopes(conn, "user_email_connections")


def _email_continue_scopes(conn: psycopg.Connection) -> list[Scope]:
    # A saved scan is an explicit organization choice, including for multi-org members.
    rows = conn.execute(
        'SELECT c.id, c.provider, c.user_id, s.org_id, o.timezone FROM email_signal_sync_states s '
        'JOIN user_email_connections c ON c.id = s.connection_id '
        'JOIN user_orgs uo ON uo.user_id = c.user_id AND uo.org_id = s.org_id '
        'JOIN orgs o ON o.id = s.org_id WHERE s.checkpoint IS NOT NULL AND o.automation_enabled '
        'AND s.account_generation IS NOT DISTINCT FROM c.signal_account_generation '
        "AND EXISTS (SELECT 1 FROM org_entitlements e WHERE e.org_id = s.org_id AND e.enabled AND e.agent_name = 'project_signals')"
    ).fetchall()
    return _selected_reads(conn, [Scope(f"{r['org_id']}:{r['id']}", str(r['org_id']),
                  dict(provider=r['provider'], user_id=str(r['user_id']), connection_id=str(r['id'])), r['timezone'])
            for r in rows], lambda s: pilot_setup.personal_type(s.payload['provider'], 'email'))


def _refresh_or_reauth(
    conn, scope: Scope, client, fetch_connection, get_valid_access_token, auth_error, what: str,
) -> dict | None:
    """The transcript pulls' `prepare` step (personal_pull.refresh_or_reauth): refresh the token
    here rather than inside the pull, so a rotated token is saved even if the pull then fails."""
    from pmo_agents import personal_pull
    return personal_pull.refresh_or_reauth(
        conn, scope.org_id, scope.payload["user_id"], scope.payload.get("connection_id", scope.key),
        scope.payload["provider"], client, fetch=fetch_connection, token=get_valid_access_token,
        auth_error=auth_error, what=what)


def _prepare_personal_pull(kind: str, clients: Callable[[JobContext], dict]):
    def prepare(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict | None:
        from pmo_agents import personal_pull
        return personal_pull.prepare(conn, kind, scope.org_id, scope.payload["user_id"],
                                     scope.payload.get("connection_id", scope.key), scope.payload["provider"],
                                     clients(ctx)[scope.payload["provider"]])
    return prepare


_prepare_calendar_pull = _prepare_personal_pull("calendar", lambda ctx: ctx.calendar_clients)


def _run_calendar_pull(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    client = ctx.calendar_clients[scope.payload["provider"]]
    return pull_calendar_events_as_signal(conn, scope.org_id, scope.payload["user_id"], scope.key, client)


_prepare_email_pull = _prepare_personal_pull("email", lambda ctx: ctx.email_clients)


def _run_email_pull(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    client = ctx.email_clients[scope.payload["provider"]]
    return pull_emails_as_signal(conn, scope.org_id, scope.payload["user_id"], scope.key, client)


def _run_email_continue(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    return pull_emails_as_signal(conn, scope.org_id, scope.payload['user_id'], scope.payload['connection_id'],
                                 ctx.email_clients[scope.payload['provider']], require_pending=True)


# --- project signal scan --------------------------------------------------------------------

def _in_window(conn: psycopg.Connection, scopes: list[Scope], job_name: str, now: datetime | None = None, *,
               once: bool = False, after_drain: bool = False) -> list[Scope]:
    """Paid work, gated by each org's analysis mode (analysis_window.gate): continuous orgs keep the
    job's own schedule, daily orgs run only inside an open window, due on every tick there."""
    now = now or _utcnow()
    out = []
    for scope in scopes:
        verdict = analysis_window.gate(conn, scope.org_id, job_name, scope.key, now, once=once, after_drain=after_drain)
        if verdict == analysis_window.SCHEDULE:
            out.append(scope)
        elif verdict == analysis_window.RUN:
            out.append(replace(scope, always_due=True))
    return out


def _signal_scan_scopes(conn: psycopg.Connection, now: datetime | None = None) -> list[Scope]:
    """Only orgs with automation on that are entitled AND have something scannable, so an idle org
    costs no LLM call and leaves no job_runs row. A message that has used up its scan attempts is
    not scannable. Daily-mode orgs only inside their analysis window."""
    rows = conn.execute(
        "SELECT DISTINCT im.org_id, o.timezone FROM inbox_messages im JOIN orgs o ON o.id = im.org_id "
        "WHERE im.source_state = 'current' AND im.access_mode <> 'revoked' "
        "AND (NOT im.is_personal OR EXISTS (SELECT 1 FROM user_orgs uo WHERE uo.org_id = im.org_id "
        "AND uo.user_id = im.owner_user_id)) "
        "AND im.status = 'new' AND im.scan_attempts < %s AND o.automation_enabled AND EXISTS ("
        "  SELECT 1 FROM org_entitlements e WHERE e.org_id = im.org_id AND e.enabled "
        "  AND e.agent_name = 'project_signals')",
        (MAX_SCAN_ATTEMPTS,),
    ).fetchall()
    return _in_window(conn, [Scope(str(r["org_id"]), str(r["org_id"]), timezone=r["timezone"]) for r in rows],
                      "signal_scan", now)


def _run_signal_scan(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    """Reuse exact prior classifications even when no paid AI calls remain.

    The allowance caps only fresh model classifications. Cached exact repeats are deterministic work
    and may continue at zero model cost, matching the worker-limit rule that non-AI work carries on.
    """
    allowance = llm_call_allowance(conn, scope.org_id, ctx.clock())
    meter = ctx.llm_meter()
    result = scan_inbox_for_project_signals(
        conn, scope.org_id, max_messages=SIGNAL_SCAN_BATCH, llm_client=meter,
        max_ai_classifications=allowance,
    )
    if allowance <= 0 and result["messages_scanned"] == 0:
        return {**skipped_for_limit(conn, scope.org_id), "llm": meter.usage}
    return {**result, "llm": meter.usage}


# --- automatic Teams transcript retrieval ----------------------------------------------------

def _meeting_transcript_sync_scopes(conn: psycopg.Connection, *, pending_only: bool = False) -> list[Scope]:
    """Explicit org+connection bindings only; a personal Microsoft account may belong to many orgs.
    pending_only: just scans already under way, so continuation never starts a fresh window."""
    rows = conn.execute(
        "SELECT s.org_id, s.connection_id, c.user_id, o.timezone "
        "FROM meeting_transcript_sync_states s "
        "JOIN user_calendar_connections c ON c.id = s.connection_id "
        "JOIN user_orgs uo ON uo.org_id = s.org_id AND uo.user_id = c.user_id "
        "JOIN orgs o ON o.id = s.org_id "
        "WHERE s.enabled AND c.provider = 'microsoft' AND c.transcripts_enabled "
        + ("AND s.checkpoint IS NOT NULL " if pending_only else "")
        + "AND o.automation_enabled AND o.meeting_analysis_enabled "
        "AND EXISTS (SELECT 1 FROM org_entitlements e WHERE e.org_id = s.org_id "
        "AND e.enabled AND e.agent_name = 'project_signals') "
        "ORDER BY s.org_id, s.connection_id"
    ).fetchall()
    return [
        Scope(
            f"{r['org_id']}:{r['connection_id']}", str(r["org_id"]),
            dict(provider="microsoft", user_id=str(r["user_id"]), connection_id=str(r["connection_id"])),
            r["timezone"],
        )
        for r in rows
    ]


def _meeting_transcript_continue_scopes(conn: psycopg.Connection) -> list[Scope]:
    return _meeting_transcript_sync_scopes(conn, pending_only=True)


def _prepare_meeting_transcript_sync(
    conn: psycopg.Connection, scope: Scope, ctx: JobContext,
) -> dict | None:
    connection_id = scope.payload["connection_id"]
    # Lock the credential/membership in prepare so a rotated Microsoft refresh token survives even
    # when the later Graph read fails and the run transaction rolls back.
    conn.execute(
        "SELECT id FROM user_calendar_connections WHERE id = %s AND user_id = %s FOR UPDATE",
        (connection_id, scope.payload["user_id"]),
    ).fetchone()
    if not conn.execute(
        "SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s FOR KEY SHARE",
        (scope.org_id, scope.payload["user_id"]),
    ).fetchone():
        return {"status": "membership_removed"}
    return _refresh_or_reauth(
        conn, scope, ctx.calendar_clients["microsoft"],
        fetch_calendar_connection, get_calendar_access_token, CalendarAuthError, "Teams transcripts",
    )


def _run_meeting_transcript_sync(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    return pull_microsoft_transcripts(
        conn, scope.org_id, scope.payload["user_id"], scope.payload["connection_id"],
        ctx.calendar_clients["microsoft"], now=ctx.clock(),
    )


def _run_meeting_transcript_continue(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    return pull_microsoft_transcripts(
        conn, scope.org_id, scope.payload["user_id"], scope.payload["connection_id"],
        ctx.calendar_clients["microsoft"], require_pending=True, now=ctx.clock(),
    )


# --- Zoom, Webex and Google Meet transcripts -------------------------------------------------

def _meeting_platform_scopes(conn: psycopg.Connection, *, pending_only: bool = False) -> list[Scope]:
    """Each person's meeting platform connection that an organization opted into, in orgs with
    meeting analysis and automation on -- the same gates as Teams transcripts."""
    rows = conn.execute(
        "SELECT s.org_id, s.connection_id, c.user_id, c.provider, o.timezone "
        "FROM meeting_platform_sync_states s "
        "JOIN meeting_platform_connections c ON c.id = s.connection_id "
        "JOIN user_orgs uo ON uo.org_id = s.org_id AND uo.user_id = c.user_id "
        "JOIN orgs o ON o.id = s.org_id "
        "WHERE s.enabled AND o.automation_enabled AND o.meeting_analysis_enabled "
        + ("AND s.checkpoint IS NOT NULL " if pending_only else "")
        + "AND EXISTS (SELECT 1 FROM org_entitlements e WHERE e.org_id = s.org_id "
        "AND e.enabled AND e.agent_name = 'project_signals') ORDER BY s.org_id, s.connection_id"
    ).fetchall()
    return [Scope(f"{r['org_id']}:{r['connection_id']}", str(r["org_id"]),
                  dict(provider=r["provider"], user_id=str(r["user_id"]), connection_id=str(r["connection_id"])),
                  r["timezone"]) for r in rows]


def _prepare_meeting_platform_sync(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict | None:
    from pmo_agents.meeting_platforms import tools as platform_tools
    from pmo_agents.meeting_platforms.base import PROVIDERS, MeetingPlatformAuthError
    # Lock the connection so a rotated refresh token is saved even if the later read fails.
    conn.execute("SELECT id FROM meeting_platform_connections WHERE id = %s AND user_id = %s FOR UPDATE",
                 (scope.payload["connection_id"], scope.payload["user_id"])).fetchone()
    if not conn.execute("SELECT 1 FROM user_orgs WHERE org_id = %s AND user_id = %s FOR KEY SHARE",
                        (scope.org_id, scope.payload["user_id"])).fetchone():
        return {"status": "membership_removed"}
    client = ctx.meeting_platform_clients.get(scope.payload["provider"])
    if client is None or not client.configured:
        return {"status": "not_configured"}
    return _refresh_or_reauth(
        conn, scope, client, platform_tools.fetch_connection, platform_tools.get_valid_access_token,
        MeetingPlatformAuthError, f"{PROVIDERS[scope.payload['provider']]} transcripts",
    )


def _run_meeting_platform_sync(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    from pmo_agents.meeting_platforms.tools import pull_transcripts
    return pull_transcripts(conn, scope.org_id, scope.payload["user_id"], scope.payload["connection_id"],
                            ctx.meeting_platform_clients[scope.payload["provider"]], now=ctx.clock())


def _run_meeting_platform_continue(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    from pmo_agents.meeting_platforms.tools import pull_transcripts
    return pull_transcripts(conn, scope.org_id, scope.payload["user_id"], scope.payload["connection_id"],
                            ctx.meeting_platform_clients[scope.payload["provider"]], require_pending=True,
                            now=ctx.clock())


# --- meeting transcripts ----------------------------------------------------------------------

def _meeting_process_scopes(conn: psycopg.Connection, now: datetime | None = None) -> list[Scope]:
    """Orgs whose Owner turned meeting analysis on, with automation on, the entitlement, and a
    transcript waiting -- so an org with nothing to read costs nothing."""
    rows = conn.execute(
        "SELECT DISTINCT m.org_id, o.timezone FROM meeting_records m JOIN orgs o ON o.id = m.org_id "
        "WHERE m.status = 'queued' AND m.process_attempts < %s AND o.automation_enabled "
        "AND o.meeting_analysis_enabled AND EXISTS ("
        "  SELECT 1 FROM org_entitlements e WHERE e.org_id = m.org_id AND e.enabled "
        "  AND e.agent_name = 'project_signals')",
        (MAX_MEETING_ATTEMPTS,),
    ).fetchall()
    return _in_window(conn, [Scope(str(r["org_id"]), str(r["org_id"]), timezone=r["timezone"]) for r in rows],
                      "meeting_process", now)


def _run_meeting_process(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    """About two LLM calls a meeting (attribution when needed, then extraction), so the batch is
    capped by the org's remaining allowance."""
    allowance = llm_call_allowance(conn, scope.org_id, ctx.clock())
    if allowance < 2:
        return skipped_for_limit(conn, scope.org_id)
    meter = ctx.llm_meter().with_stage("meeting_extract")
    result = process_meetings(conn, scope.org_id, max_meetings=min(MEETING_BATCH, allowance // 2), llm_client=meter)
    return {**result, "llm": meter.usage}


# --- bounded follow-up reviews ----------------------------------------------------------------

def _follow_up_due_scopes(conn: psycopg.Connection) -> list[Scope]:
    """Orgs with at least one time-based follow-up whose review time has arrived."""
    rows = conn.execute(
        "SELECT DISTINCT f.org_id, o.timezone FROM follow_up_reviews f "
        "JOIN orgs o ON o.id = f.org_id "
        "WHERE (f.status = 'scheduled' OR (f.status = 'due' AND f.is_personal AND NOT EXISTS ("
        "SELECT 1 FROM portfolio_findings pf WHERE pf.org_id = f.org_id AND pf.evidence_refs @> "
        "jsonb_build_array(jsonb_build_object('follow_up_review_id', f.id::text))))) "
        "AND f.trigger_type = 'time' AND f.review_at <= now() "
        "AND o.automation_enabled"
    ).fetchall()
    return [Scope(str(r["org_id"]), str(r["org_id"]), timezone=r["timezone"]) for r in rows]


def _run_follow_up_due(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    """Promote due records only; deciding what analysis/action follows stays a separate bounded step."""
    due = fetch_due_follow_ups(conn, ctx.clock(), org_id=scope.org_id)
    from pmo_agents.portfolio_intelligence.personal_follow_ups import promote_due
    promote_due(conn, scope.org_id, ctx.clock())
    return {"due": len(due), "follow_up_ids": [str(r["id"]) for r in due]}


# --- project cycle ---------------------------------------------------------------------------

# A changed project costs at most about four LLM calls; below this the org's allowance is treated as
# spent. The cap is checked once up front, so one cycle can overshoot it by a few calls, never more.
PROJECT_CYCLE_MIN_ALLOWANCE = 4

# The specialists a project cycle dispatches to. An org with none of them has nothing for it to do.
_CYCLE_AGENTS = ["task_updates", "status", "risk", "comms"]


def _project_cycle_scopes(conn: psycopg.Connection, now: datetime | None = None) -> list[Scope]:
    """Every finalized project of an org with automation on that is entitled to at least one of the
    agents the cycle runs (each step is still entitlement-checked individually)."""
    rows = conn.execute(
        "SELECT p.id, p.org_id, o.timezone FROM projects p JOIN orgs o ON o.id = p.org_id "
        "WHERE p.status = 'finalized' AND o.automation_enabled AND EXISTS ("
        "  SELECT 1 FROM org_entitlements e WHERE e.org_id = p.org_id AND e.enabled AND e.agent_name = ANY(%s)"
        ") ORDER BY p.finalized_at NULLS LAST, p.id",
        (_CYCLE_AGENTS,),
    ).fetchall()
    return _in_window(conn, [Scope(str(r["id"]), str(r["org_id"]), timezone=r["timezone"]) for r in rows],
                      "project_cycle", now, once=True)


def _last_successful_run_started(conn: psycopg.Connection, job_name: str, scope_key: str) -> datetime | None:
    row = conn.execute(
        "SELECT max(started_at) AS started FROM job_runs WHERE job_name = %s AND scope_key = %s AND status = 'succeeded'",
        (job_name, scope_key),
    ).fetchone()
    return row["started"]


def _summarize_cycle(entry: dict) -> dict:
    """A cycle result small enough to keep in job_runs: each step's outcome, plus what a gated step
    chose to skip."""
    summary: dict = {}
    for step in ("task_updates", "status", "risk", "comms"):
        out = entry.get(step)
        if out is None:
            continue
        summary[step] = out["outcome"]
        skipped = (out.get("data") or {}).get("skipped")
        if skipped:
            summary[f"{step}_skipped"] = skipped
    if entry.get("conflict"):
        summary["conflict_detected"] = entry["conflict"]["conflict_detected"]
    return summary


def _run_project_cycle(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    """One project through the same steps `scheduled-cycle` runs, with change-gating on: a project
    whose deterministic status, findings and evidence have not changed costs no LLM calls."""
    now = ctx.clock()
    if llm_call_allowance(conn, scope.org_id, now) < PROJECT_CYCLE_MIN_ALLOWANCE:
        return skipped_for_limit(conn, scope.org_id)

    since = _last_successful_run_started(conn, "project_cycle", scope.key) or datetime.min.replace(tzinfo=timezone.utc)
    meter = ctx.llm_meter().with_stage("project_cycle")
    entry = run_project_cycle(
        conn, scope.org_id, scope.key, llm_client=meter, email_sender=ctx.email_sender,
        gate=CycleGate(task_updates_since=since), now=now,
    )
    return {**_summarize_cycle(entry), "llm": meter.usage}


# --- portfolio cycle and digests -------------------------------------------------------------

# One rollup or one digest is a single short conversation with the model; below this the org's
# allowance is treated as spent.
SINGLE_AGENT_MIN_ALLOWANCE = 2


def _org_scopes_entitled_to(conn: psycopg.Connection, agent_name: str) -> list[Scope]:
    """Every org with automation on that is entitled to `agent_name` and has a finalized project
    to report on."""
    rows = conn.execute(
        "SELECT o.id, o.timezone FROM orgs o WHERE o.automation_enabled "
        "AND EXISTS (SELECT 1 FROM org_entitlements e WHERE e.org_id = o.id AND e.enabled AND e.agent_name = %s) "
        "AND EXISTS (SELECT 1 FROM projects p WHERE p.org_id = o.id AND p.status = 'finalized') "
        "ORDER BY o.created_at, o.id",
        (agent_name,),
    ).fetchall()
    return [Scope(str(r["id"]), str(r["id"]), timezone=r["timezone"]) for r in rows]


def _portfolio_cycle_scopes(conn: psycopg.Connection, now: datetime | None = None) -> list[Scope]:
    return _in_window(conn, _org_scopes_entitled_to(conn, "portfolio"), "portfolio_cycle", now, once=True)


def _run_portfolio_cycle(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    """Refresh deterministic cross-project intelligence, then run the normal portfolio rollup.

    Cross-project impact and contradiction detection cost no model calls, so they still refresh
    even when the org has exhausted its LLM allowance.
    """
    now = ctx.clock()
    cross_project_count = refresh_cross_project_findings(conn, scope.org_id)
    contradictions_found = detect_proposal_contradictions(conn, scope.org_id)
    contradiction_attention = promote_open_contradictions_to_attention(conn, scope.org_id)
    # Alerts cost no model calls either, so they go out even when the LLM allowance is spent.
    alerts = send_attention_alerts(conn, scope.org_id, email_sender=ctx.email_sender)

    if llm_call_allowance(conn, scope.org_id, now) < SINGLE_AGENT_MIN_ALLOWANCE:
        return {
            **skipped_for_limit(conn, scope.org_id),
            "cross_project_findings": cross_project_count,
            "contradictions_found": contradictions_found,
            "contradictions_promoted": contradiction_attention,
            "attention_alerts": alerts,
        }

    meter = ctx.llm_meter()
    rollup = run_portfolio_rollup(conn, scope.org_id, llm_client=meter.with_stage("portfolio_rollup"), only_if_material=True)
    result: dict = {
        "portfolio_report_id": rollup["portfolio_report_id"],
        "cross_project_findings": cross_project_count,
        "contradictions_found": contradictions_found,
        "contradictions_promoted": contradiction_attention,
        "attention_alerts": alerts,
    }
    from pmo_agents.pilot_scope import paused
    if rollup.get("skipped"):
        result["skipped"] = rollup["skipped"]
    elif not paused("comms_cadence"):
        comms = run_portfolio_comms_cadence(conn, scope.org_id, llm_client=meter.with_stage("portfolio_comms"), now=now, gated=True)
        if comms is not None:
            result["comms"] = comms["outcome"]
    return {**result, "llm": meter.usage}


def _industry_watch_scopes(conn: psycopg.Connection) -> list[Scope]:
    """Orgs with automation on whose Owner turned industry watch on (it searches the web, billed)."""
    rows = conn.execute(
        "SELECT o.id, o.timezone FROM orgs o JOIN industry_watch_profiles w ON w.org_id = o.id "
        "WHERE o.automation_enabled AND w.enabled ORDER BY o.created_at, o.id"
    ).fetchall()
    return [Scope(str(r["id"]), str(r["id"]), timezone=r["timezone"]) for r in rows]


def _run_industry_watch(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    """The weekly check and a requested "Check now" alike: web searches are the costliest AI use, so
    both wait when the org's daily AI limit is spent."""
    if llm_call_allowance(conn, scope.org_id, ctx.clock()) < SINGLE_AGENT_MIN_ALLOWANCE:
        return skipped_for_limit(conn, scope.org_id)
    meter = ctx.llm_meter()
    result = run_industry_watch(conn, scope.org_id, meter.with_stage("industry_watch"))
    return {**result, "llm": meter.usage}


def _requested_industry_watch_scopes(conn: psycopg.Connection) -> list[Scope]:
    """Orgs whose Owner pressed "Check now". Unlike the weekly check this doesn't wait for the org's
    automation switch: the Owner asked for this one run, and the page tells them it's on its way."""
    rows = conn.execute(
        "SELECT o.id, o.timezone FROM industry_watch_profiles w JOIN orgs o ON o.id = w.org_id "
        "WHERE w.enabled AND w.check_requested_at IS NOT NULL ORDER BY w.check_requested_at"
    ).fetchall()
    return [Scope(str(r["id"]), str(r["id"]), timezone=r["timezone"]) for r in rows]


def _prepare_requested_industry_watch(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> None:
    """Clears the request before the search runs, in the savepoint that survives a failure: a check
    that fails is reported on the page once, not retried every 30 seconds at the org's expense."""
    industry_tools.clear_check_request(conn, scope.org_id)


def _today_scan_scopes(conn: psycopg.Connection) -> list[Scope]:
    """Orgs with automation on and something to scan: a project or a connected source."""
    rows = conn.execute(
        "SELECT o.id, o.timezone FROM orgs o WHERE o.automation_enabled AND ("
        "  EXISTS (SELECT 1 FROM projects p WHERE p.org_id = o.id AND p.status = 'finalized')"
        "  OR EXISTS (SELECT 1 FROM org_connectors c WHERE c.org_id = o.id AND c.enabled)"
        ") ORDER BY o.created_at, o.id"
    ).fetchall()
    return [Scope(str(r["id"]), str(r["id"]), timezone=r["timezone"]) for r in rows]


def _run_today_scan(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    """Today's checks every 30 minutes; the connectors already sync on their own schedules. No AI."""
    return today_scan.summary(today_scan.run_checks(conn, scope.org_id, ctx.clock()))


def _reasoning_eligible(conn: psycopg.Connection) -> list[Scope]:
    """Orgs with automation on and project signals that have something to reason about: a current
    source or a finalized project."""
    rows = conn.execute(
        "SELECT o.id, o.timezone FROM orgs o WHERE o.automation_enabled "
        "AND EXISTS (SELECT 1 FROM org_entitlements e WHERE e.org_id = o.id AND e.enabled AND e.agent_name = 'project_signals') "
        "AND (EXISTS (SELECT 1 FROM inbox_messages m WHERE m.org_id = o.id AND m.source_state = 'current') "
        "     OR EXISTS (SELECT 1 FROM projects p WHERE p.org_id = o.id AND p.status = 'finalized')) "
        "ORDER BY o.created_at, o.id",
    ).fetchall()
    return [Scope(str(r["id"]), str(r["id"]), timezone=r["timezone"]) for r in rows]


def _portfolio_reasoning_scopes(conn: psycopg.Connection, now: datetime | None = None) -> list[Scope]:
    """In daily mode, once per window, after the window has read what was waiting."""
    return _in_window(conn, _reasoning_eligible(conn), analysis_window.REASONING_JOB, now,
                      once=True, after_drain=True)


# --- analysis windows ------------------------------------------------------------------------

def _analysis_open_scopes(conn: psycopg.Connection, now: datetime | None = None) -> list[Scope]:
    """Scheduled-mode orgs (daily or twice daily) with automation on whose analysis time has passed
    since their last scheduled window, and no window open. Checked every tick, but only a due org
    gets a job_runs row."""
    rows = conn.execute(
        "SELECT o.id, o.timezone FROM orgs o WHERE o.automation_enabled AND o.analysis_mode <> 'continuous' "
        "AND NOT EXISTS (SELECT 1 FROM analysis_windows w WHERE w.org_id = o.id AND w.closed_at IS NULL) "
        "ORDER BY o.created_at, o.id"
    ).fetchall()
    now = now or _utcnow()
    return [Scope(str(r["id"]), str(r["id"]), timezone=r["timezone"], always_due=True)
            for r in rows if analysis_window.scheduled_due(conn, str(r["id"]), now)]


def _run_analysis_open(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    window_id = analysis_window.open_new(conn, scope.org_id, "scheduled", ctx.clock())
    return {"window_id": window_id, "waiting": analysis_window.waiting(conn, scope.org_id)}


def _analysis_close_scopes(conn: psycopg.Connection) -> list[Scope]:
    """Every open window, refreshes included."""
    rows = conn.execute(
        "SELECT w.org_id, o.timezone FROM analysis_windows w JOIN orgs o ON o.id = w.org_id "
        "WHERE w.closed_at IS NULL ORDER BY w.opened_at"
    ).fetchall()
    return [Scope(str(r["org_id"]), str(r["org_id"]), timezone=r["timezone"], always_due=True) for r in rows]


def _run_analysis_close(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    """The catalog runs this after every paid step; analysis_window decides whether the window's
    work is done."""
    has_reasoning = any(s.org_id == scope.org_id for s in _reasoning_eligible(conn))
    return analysis_window.close_if_done(conn, scope.org_id, ctx.clock(), has_reasoning=has_reasoning)


def _run_portfolio_reasoning(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    """Every audience's reasoning pass. A pass whose input is unchanged costs nothing; the rest stay
    within the org's remaining daily allowance and wait for the next run once it's spent."""
    allowance = llm_call_allowance(conn, scope.org_id, ctx.clock())
    if allowance < SINGLE_AGENT_MIN_ALLOWANCE:
        return skipped_for_limit(conn, scope.org_id)
    meter = ctx.llm_meter()
    result = portfolio_reasoning.run_all(conn, scope.org_id, llm_client=meter, now=ctx.clock(), max_calls=allowance)
    return {**result, "llm": meter.usage}


def _jira_site_scopes(conn: psycopg.Connection) -> list[Scope]:
    """Connected Jira sites of orgs with automation on: checked daily for projects added since the
    last import, which Today then asks the Owner about. One Jira request per site; no AI."""
    rows = conn.execute(
        "SELECT oc.id, oc.org_id, o.timezone FROM org_connectors oc JOIN orgs o ON o.id = oc.org_id "
        "WHERE oc.connector_type = %s AND oc.enabled AND o.automation_enabled ORDER BY oc.created_at",
        (jira_import.SITE_TYPE,),
    ).fetchall()
    return _selected_reads(conn, [Scope(str(r["id"]), str(r["org_id"]), timezone=r["timezone"]) for r in rows],
                           lambda s: jira_import.SITE_TYPE)


def _run_jira_site_discovery(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    if not pilot_setup.read_allowed(conn, scope.org_id, jira_import.SITE_TYPE):
        return pilot_setup.skipped_read()
    return {"new_projects": jira_import.find_new_projects(conn, scope.org_id, scope.key, now=ctx.clock())}


def _digest_scopes(conn: psycopg.Connection) -> list[Scope]:
    return _org_scopes_entitled_to(conn, "digest")


def _make_digest_runner(period_type: str) -> Callable[[psycopg.Connection, Scope, JobContext], dict]:
    def run(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
        """A digest for a period with nothing in it is skipped rather than sent (and not saved, so the
        next one still covers the gap)."""
        if llm_call_allowance(conn, scope.org_id, ctx.clock()) < SINGLE_AGENT_MIN_ALLOWANCE:
            return skipped_for_limit(conn, scope.org_id)

        meter = ctx.llm_meter().with_stage("digest")
        digest = run_digest_generation(
            conn, scope.org_id, period_type, llm_client=meter, email_sender=ctx.email_sender, only_if_changed=True,
        )
        result = {"notification_id": digest["notification_id"], "llm": meter.usage}
        if digest.get("skipped"):
            result["skipped"] = digest["skipped"]
        return result

    return run


# --- maintenance ----------------------------------------------------------------------------

def _global_scopes(conn: psycopg.Connection) -> list[Scope]:
    return [Scope(GLOBAL_SCOPE)]


def _run_cleanup_rate_limit_attempts(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    return {"deleted": cleanup_rate_limit_attempts(conn)}


def _run_enforce_billing_grace_period(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    return {"orgs": enforce_grace_period(conn)}


def _run_end_design_partner_terms(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    from pmo_agents.billing import design_partner
    return {"ended": design_partner.end_due(conn, now=ctx.clock())}


def _design_partner_reminder_scopes(conn: psycopg.Connection) -> list[Scope]:
    from pmo_agents.billing import design_partner
    return [Scope(org, org) for org in design_partner.reminder_orgs(conn)]


def _run_design_partner_reminder(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    from pmo_agents.billing import design_partner
    from pmo_agents.config import settings
    from pmo_agents.notifications.email import default_email_sender
    return {"sent": design_partner.send_expiry_reminder(
        conn, scope.org_id, ctx.email_sender or default_email_sender(),
        base_url=settings.app_base_url or "", now=ctx.clock())}


def _run_prune_job_runs(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    return {"deleted": prune_job_runs(conn)}


def _run_expire_mcp_sign_ins(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    from pmo_agents import mcp_audit, mcp_quota
    from pmo_agents.mcp_auth import expire_old
    from pmo_agents import host_evidence_store
    return {"deleted": expire_old(conn), "audit_events_deleted": mcp_audit.prune(conn),
            "quota_windows_deleted": mcp_quota.prune(conn),
            "host_evidence_deleted": host_evidence_store.purge_expired(conn)}


def _run_support_escalations(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    from pmo_agents import support_cases, support_notifications
    from pmo_agents.config import settings
    from pmo_agents.notifications.email import default_email_sender
    from pmo_agents.support import product_help
    now = ctx.clock()
    queued = support_cases.queue_alerts(conn, now=now)
    contacts = {role: product_help(email=email)["support_email"] for role, email in (
        ("primary", settings.support_primary_email), ("backup", settings.support_backup_email))}
    sender = ctx.email_sender or default_email_sender()
    result = support_cases.send_alerts(conn, sender, contacts, now=now)
    notices_queued = support_notifications.queue(conn, now=now)
    notices = support_notifications.dispatch(conn,sender,base_url=settings.app_base_url or "",now=now)
    outstanding = conn.execute("""SELECT count(*) AS n FROM support_case_alerts
        WHERE sent_at IS NULL AND cancelled_at IS NULL AND last_error IS NOT NULL""").fetchone()["n"]
    notification_failures = conn.execute("""SELECT count(*) AS n FROM support_case_notifications
        WHERE sent_at IS NULL AND cancelled_at IS NULL AND last_error IS NOT NULL
        AND last_error != 'unverified_contact'""").fetchone()["n"]
    errors = {"delivery": "Support notifications are pending after a delivery or configuration failure."} if outstanding or notification_failures else {}
    return {"queued": queued, **result, "customer_notices_queued": notices_queued, "customer_notices": notices, "errors": errors}


def _lite_signup_scopes(conn: psycopg.Connection) -> list[Scope]:
    rows = conn.execute(
        "SELECT org_id FROM agent_config WHERE agent_name='operator_notifications' AND config_key='lite_signup' "
        "AND org_id IS NOT NULL ORDER BY updated_at").fetchall()
    return [Scope(str(r["org_id"]), str(r["org_id"])) for r in rows]


def _run_lite_signup_notice(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    from pmo_agents.config import settings
    from pmo_agents.notifications.email import default_email_sender

    # Only the worker can read the pending row under lock. Rollback restores it on delivery failure.
    row = conn.execute(
        "DELETE FROM agent_config WHERE org_id=%s AND agent_name='operator_notifications' "
        "AND config_key='lite_signup' RETURNING updated_at", (scope.org_id,)).fetchone()
    if row is None:
        return {"sent": False}
    recipient = settings.lite_signup_notify_email.strip()
    if not recipient:
        operators = conn.execute("SELECT email FROM users WHERE is_operator ORDER BY email LIMIT 2").fetchall()
        if len(operators) != 1:
            raise RuntimeError("Set LITE_SIGNUP_NOTIFY_EMAIL to select the signup notification recipient.")
        recipient = operators[0]["email"]
    body = f"A new Ondatrace Lite account was activated at {row['updated_at']:%Y-%m-%d %H:%M %Z}."
    if settings.app_base_url:
        body += f"\n\nView the account: {settings.app_base_url.rstrip('/')}/admin/customers/accounts/{scope.org_id}"
    sender = ctx.email_sender or default_email_sender()
    if not sender.configured or sender.send([recipient], "New Ondatrace Lite signup", body) is False:
        raise RuntimeError("Lite signup notification email was not accepted for delivery.")
    return {"sent": True}


def _run_site_health(conn: psycopg.Connection, scope: Scope, ctx: JobContext) -> dict:
    # A bug in the run checks must not stop the site check, which is the alert that matters most.
    try:
        with conn.transaction():
            run_problems = [p.text for p in find_run_problems(conn, build_catalog(), ctx.clock())]
    except Exception as exc:  # noqa: BLE001 -- reported as a problem of its own, below
        sentry_sdk.capture_exception(exc)
        run_problems = [f"Ondatrace couldn't check how the background jobs are doing ({type(exc).__name__})."]
    try:
        from pmo_agents import mcp_audit
        with conn.transaction():
            run_problems += mcp_audit.find_anomalies(conn)
    except Exception as exc:  # noqa: BLE001 -- never let the assistant checks hide the site check
        sentry_sdk.capture_exception(exc)
        run_problems.append(f"Ondatrace couldn't check assistant activity ({type(exc).__name__}).")
    try:
        from pmo_agents import usage_meter
        with conn.transaction():
            usage_meter.notify_thresholds(conn)
    except Exception as exc:  # noqa: BLE001 -- a notice failing must never hide the site check
        sentry_sdk.capture_exception(exc)
    return check_and_alert(conn, email_sender=ctx.email_sender, extra_problems=run_problems)


def build_catalog() -> list[JobSpec]:
    """Order matters within a tick: inbox pulls run before the signal scan so newly pulled messages
    are scanned in the same tick (subject to the scan's own schedule), and the project cycles run
    before the portfolio cycle and the digests that report on what they found. Jobs of a feature
    paused for the pilot (pilot_scope.py) are left out, so they never run. Paid add-on jobs
    always run only for explicitly entitled teams, independently of those pilot switches."""
    from pmo_agents.pilot_scope import ADDONS, paused
    catalog = []
    for spec in _full_catalog():
        feature = _JOB_FEATURES.get(spec.name)
        if feature in ADDONS:
            spec = replace(spec, list_scopes=_only_addon_orgs(spec.list_scopes, feature))
        elif feature and paused(feature):
            continue
        catalog.append(spec)
    return catalog


def _only_addon_orgs(list_scopes, feature: str):
    from pmo_agents.pilot_scope import org_has_addon

    def scopes(conn: psycopg.Connection) -> list[Scope]:
        return [s for s in list_scopes(conn) if s.org_id and org_has_addon(conn, s.org_id, feature)]
    return scopes


# The pausable feature each job belongs to; jobs not listed are part of the pilot.
_JOB_FEATURES = {
    "industry_watch": "industry_watch",
    industry_tools.REQUESTED_CHECK_JOB: "industry_watch",
    **{f"digest_{period}": "digests" for period in DIGEST_SCHEDULES},
}


def _full_catalog() -> list[JobSpec]:
    return [
        JobSpec("connector_sync", CONNECTOR_SYNC_SCHEDULE, _connector_sync_scopes, _run_connector_sync, backs_off=True),
        JobSpec("slack_channel_discovery", CONNECTOR_SYNC_SCHEDULE, _slack_discovery_scopes,
                _run_slack_discovery, result_error=batch_result_error),
        JobSpec(
            "connector_sync_triggered", CONNECTOR_SYNC_TRIGGERED_SCHEDULE,
            _triggered_connector_sync_scopes, _run_triggered_connector_sync,
        ),
        JobSpec("calendar_pull", INBOX_PULL_SCHEDULE, _calendar_pull_scopes, _run_calendar_pull, _prepare_calendar_pull,
                backs_off=True),
        JobSpec("email_pull", INBOX_PULL_SCHEDULE, _email_pull_scopes, _run_email_pull, _prepare_email_pull, backs_off=True),
        JobSpec("email_continue", CONNECTOR_SYNC_TRIGGERED_SCHEDULE, _email_continue_scopes,
                _run_email_continue, _prepare_email_pull),
        JobSpec("analysis_window_open", ANALYSIS_WINDOW_SCHEDULE, _analysis_open_scopes, _run_analysis_open,
                clocked=True),
        JobSpec("signal_scan", SIGNAL_SCAN_SCHEDULE, _signal_scan_scopes, _run_signal_scan,
                result_error=batch_result_error, clocked=True),
        JobSpec(
            "meeting_transcript_sync", MEETING_TRANSCRIPT_SYNC_SCHEDULE,
            _meeting_transcript_sync_scopes, _run_meeting_transcript_sync, _prepare_meeting_transcript_sync, backs_off=True,
        ),
        JobSpec(
            "meeting_transcript_continue", CONNECTOR_SYNC_TRIGGERED_SCHEDULE,
            _meeting_transcript_continue_scopes, _run_meeting_transcript_continue, _prepare_meeting_transcript_sync,
        ),
        JobSpec("meeting_platform_sync", MEETING_TRANSCRIPT_SYNC_SCHEDULE, _meeting_platform_scopes,
                _run_meeting_platform_sync, _prepare_meeting_platform_sync, backs_off=True),
        JobSpec("meeting_platform_continue", CONNECTOR_SYNC_TRIGGERED_SCHEDULE,
                lambda conn: _meeting_platform_scopes(conn, pending_only=True),
                _run_meeting_platform_continue, _prepare_meeting_platform_sync),
        JobSpec("meeting_process", MEETING_PROCESS_SCHEDULE, _meeting_process_scopes, _run_meeting_process,
                clocked=True),
        JobSpec("follow_up_due", FOLLOW_UP_DUE_SCHEDULE, _follow_up_due_scopes, _run_follow_up_due),
        JobSpec("jira_site_discovery", JIRA_SITE_DISCOVERY_SCHEDULE, _jira_site_scopes, _run_jira_site_discovery),
        JobSpec(today_scan.JOB_NAME, TODAY_SCAN_SCHEDULE, _today_scan_scopes, _run_today_scan),
        JobSpec("portfolio_reasoning", PORTFOLIO_REASONING_SCHEDULE, _portfolio_reasoning_scopes,
                _run_portfolio_reasoning, result_error=batch_result_error, clocked=True),
        JobSpec("project_cycle", PROJECT_CYCLE_SCHEDULE, _project_cycle_scopes, _run_project_cycle, clocked=True),
        JobSpec("portfolio_cycle", PORTFOLIO_CYCLE_SCHEDULE, _portfolio_cycle_scopes, _run_portfolio_cycle,
                clocked=True),
        # After every paid step, so a window closes only once the work it opened for has run.
        JobSpec("analysis_window_close", ANALYSIS_WINDOW_SCHEDULE, _analysis_close_scopes, _run_analysis_close),
        JobSpec("industry_watch", INDUSTRY_WATCH_SCHEDULE, _industry_watch_scopes, _run_industry_watch),
        JobSpec(
            industry_tools.REQUESTED_CHECK_JOB, CONNECTOR_SYNC_TRIGGERED_SCHEDULE,
            _requested_industry_watch_scopes, _run_industry_watch, _prepare_requested_industry_watch,
        ),
        *(
            JobSpec(f"digest_{period}", schedule, _digest_scopes, _make_digest_runner(period))
            for period, schedule in DIGEST_SCHEDULES.items()
        ),
        JobSpec("cleanup_rate_limit_attempts", MAINTENANCE_SCHEDULE, _global_scopes, _run_cleanup_rate_limit_attempts),
        JobSpec("enforce_legacy_billing_grace_period", MAINTENANCE_SCHEDULE, _global_scopes, _run_enforce_billing_grace_period),
        JobSpec("end_design_partner_terms", MAINTENANCE_SCHEDULE, _global_scopes, _run_end_design_partner_terms),
        JobSpec("design_partner_expiry_reminder", EveryInterval(timedelta(hours=1)),
                _design_partner_reminder_scopes, _run_design_partner_reminder, backs_off=True),
        JobSpec("prune_job_runs", MAINTENANCE_SCHEDULE, _global_scopes, _run_prune_job_runs),
        JobSpec("expire_mcp_sign_ins", MAINTENANCE_SCHEDULE, _global_scopes, _run_expire_mcp_sign_ins),
        JobSpec("support_escalations", SITE_HEALTH_SCHEDULE, _global_scopes, _run_support_escalations,
                result_error=batch_result_error),
        JobSpec("lite_signup_notification", EveryInterval(timedelta(minutes=1)), _lite_signup_scopes,
                _run_lite_signup_notice, backs_off=True),
        JobSpec("site_health", SITE_HEALTH_SCHEDULE, _global_scopes, _run_site_health),
    ]

