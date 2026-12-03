"""When the paid AI pipeline may run for an org: the analysis window.

Outside continuous mode, message classification, meeting processing, the project and portfolio
cycles and portfolio reasoning run only inside an analysis window. One opens at the org's analysis
time (17:00 in its own timezone unless an Admin changes it) so Today is ready for the next working
day; in twice-daily mode another opens in the morning (07:00) to catch what came in overnight. A
window also opens when someone asks for a refresh: Admins always may, members only once an Admin
allows it (orgs.member_refresh_enabled), and either way the estimated cost is shown first.
Everything that costs nothing keeps running all day: connector syncs, email/calendar pulls, Today's
checks, withdrawn-source and permission checks, follow-ups coming due.

Inside a window the paid jobs drain what's waiting (worker/jobs.py), reasoning runs once after the
backlog is read, and the window closes. In continuous mode there are no windows: the paid jobs run
on their own schedules (every 30 minutes for reasoning), as before.

Opening Today never costs a model call: it shows what the last window prepared, when that was, and
how much has arrived since.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAILY, TWICE_DAILY, CONTINUOUS = "daily", "twice_daily", "continuous"
MODES = (DAILY, TWICE_DAILY, CONTINUOUS)
DEFAULT_TIME = time(17, 0)
DEFAULT_MORNING_TIME = time(7, 0)

# Reasoning waits for the backlog to be read, but not forever: a large backlog drains over several
# ticks, and one that's still going after this gets reasoned over anyway.
DRAIN_LIMIT = timedelta(minutes=45)
# A window that hasn't closed by now is closed regardless, so a stuck job can't keep paid work
# switched on all night.
MAX_WINDOW = timedelta(hours=3)

# Rough token sizes per kind of call, for the refresh estimate only (the real cost is recorded per
# call in job_runs). Low assumes repeated messages are reused at no cost; high assumes none are.
_CALL_TOKENS = {
    "classification": (3_000, 300),
    "meeting": (8_000, 1_500),
    "reasoning": (30_000, 3_000),
}

# Monthly AI cost per active person, by mode -- PLACEHOLDERS TO VALIDATE against real invoices.
# Derived from the offline projection in RESULTS.md (2026-10-08, "design_partner" workload of about
# 10 people, Sonnet 5 standard pricing, no cache discount): every 30 minutes $95.32, evening
# $58.33, evening + morning $60.51. A refresh averaged about $0.15 there (six refreshes added
# $0.89). Real use varies a lot with how much people write and how many meetings are analyzed.
MONTHLY_USD_PER_PERSON = {DAILY: 5.80, TWICE_DAILY: 6.05, CONTINUOUS: 9.50}
TYPICAL_REFRESH_USD = 0.15


def _zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def org_settings(conn, org_id: str) -> dict:
    row = conn.execute(
        "SELECT analysis_mode, analysis_time, analysis_morning_time, member_refresh_enabled, timezone "
        "FROM orgs WHERE id = %s", (org_id,)).fetchone()
    if row is None:
        return {"mode": CONTINUOUS, "time": DEFAULT_TIME, "morning_time": DEFAULT_MORNING_TIME,
                "member_refresh": False, "timezone": "UTC"}
    return {"mode": row["analysis_mode"], "time": row["analysis_time"], "morning_time": row["analysis_morning_time"],
            "member_refresh": row["member_refresh_enabled"], "timezone": row["timezone"] or "UTC"}


def set_schedule(conn, org_id: str, mode: str, at: time, morning: time | None = None,
                 member_refresh: bool | None = None) -> None:
    if mode not in MODES:
        raise ValueError("Choose how often Ondatrace analyzes.")
    s = org_settings(conn, org_id)
    morning = morning or s["morning_time"]
    if mode == TWICE_DAILY and morning >= at:
        raise ValueError("The morning analysis has to be earlier in the day than the evening one.")
    conn.execute(
        "UPDATE orgs SET analysis_mode = %s, analysis_time = %s, analysis_morning_time = %s, "
        "member_refresh_enabled = %s WHERE id = %s",
        (mode, at, morning, s["member_refresh"] if member_refresh is None else member_refresh, org_id))


def times_for(s: dict) -> list[time]:
    """The analysis times of a scheduled mode (none in continuous mode)."""
    return {DAILY: [s["time"]], TWICE_DAILY: [s["morning_time"], s["time"]]}.get(s["mode"], [])


def can_refresh(conn, org_id: str, membership: dict) -> bool:
    """Admins can always ask for a refresh; members only when an Admin has allowed it."""
    if membership.get("is_owner") or membership.get("is_admin"):
        return True
    return bool(org_settings(conn, org_id)["member_refresh"])


def monthly_estimates(conn, org_id: str) -> dict:
    """A rough monthly AI cost for each mode, for this org's number of people (see
    MONTHLY_USD_PER_PERSON: placeholders until real usage is measured)."""
    people = max(1, conn.execute("SELECT count(*) AS n FROM user_orgs WHERE org_id = %s",
                                 (org_id,)).fetchone()["n"])
    per_mode = {mode: round(rate * people) for mode, rate in MONTHLY_USD_PER_PERSON.items()}
    return {"people": people, **per_mode,
            "twice_extra": max(1, per_mode[TWICE_DAILY] - per_mode[DAILY]),
            "continuous_extra": per_mode[CONTINUOUS] - per_mode[DAILY],
            "refresh": TYPICAL_REFRESH_USD}


def open_window(conn, org_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM analysis_windows WHERE org_id = %s AND closed_at IS NULL", (org_id,)).fetchone()
    return dict(row) if row else None


def last_closed(conn, org_id: str) -> dict | None:
    row = conn.execute(
        "SELECT * FROM analysis_windows WHERE org_id = %s AND closed_at IS NOT NULL "
        "ORDER BY opened_at DESC LIMIT 1", (org_id,)).fetchone()
    return dict(row) if row else None


def paid_work_allowed(conn, org_id: str) -> bool:
    """Whether a paid job may run for this org right now."""
    return org_settings(conn, org_id)["mode"] == CONTINUOUS or open_window(conn, org_id) is not None


def latest_boundary(now: datetime, tz_name: str, at: time) -> datetime:
    """The most recent analysis time at or before `now`, in the org's own timezone (built from the
    local date, so daylight-saving changes don't move it)."""
    tz = _zone(tz_name)
    local = now.astimezone(tz)
    boundary = datetime.combine(local.date(), at, tzinfo=tz)
    if boundary > local:
        boundary = datetime.combine(local.date() - timedelta(days=1), at, tzinfo=tz)
    return boundary


def scheduled_due(conn, org_id: str, now: datetime) -> bool:
    """A scheduled-mode org one of whose analysis times has passed since its last scheduled window.
    An org that has never had one is due straight away, so a new org gets its first analysis
    without waiting for the evening."""
    s = org_settings(conn, org_id)
    times = times_for(s)
    if not times:
        return False
    row = conn.execute(
        "SELECT max(opened_at) AS last FROM analysis_windows WHERE org_id = %s AND kind = 'scheduled'",
        (org_id,)).fetchone()
    latest = max(latest_boundary(now, s["timezone"], at) for at in times)
    return row["last"] is None or row["last"] < latest


def open_new(conn, org_id: str, kind: str, now: datetime, requested_by: str | None = None,
             estimate: dict | None = None) -> int | None:
    """Opens a window, or returns None when one is already open (a refresh joins it)."""
    from psycopg.types.json import Jsonb
    row = conn.execute(
        "INSERT INTO analysis_windows (org_id, kind, opened_at, requested_by, estimate) "
        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (org_id) WHERE closed_at IS NULL DO NOTHING RETURNING id",
        (org_id, kind, now, requested_by, Jsonb(estimate) if estimate is not None else None),
    ).fetchone()
    return row["id"] if row else None


def close(conn, window_id: int, now: datetime, reason: str) -> None:
    conn.execute("UPDATE analysis_windows SET closed_at = %s, close_reason = %s WHERE id = %s AND closed_at IS NULL",
                 (now, reason, window_id))


def ran_since(conn, job_name: str, scope_key: str, since: datetime) -> bool:
    return conn.execute(
        "SELECT 1 FROM job_runs WHERE job_name = %s AND scope_key = %s AND started_at >= %s LIMIT 1",
        (job_name, scope_key, since)).fetchone() is not None


# The job whose run marks a window's work as done (the last paid step).
REASONING_JOB = "portfolio_reasoning"
SCHEDULE, RUN, SKIP = "schedule", "run", "skip"


def gate(conn, org_id: str, job_name: str, scope_key: str, now: datetime, *,
         once: bool = False, after_drain: bool = False) -> str:
    """Whether a paid job may run for this org now.

    SCHEDULE: continuous mode, so the job's own schedule decides. RUN: inside an open window, due
    on this tick (a backlog drains in minutes). SKIP: no window, or nothing left for it to do in
    this one. `once` allows one run per window; `after_drain` holds a job until what's waiting has
    been read, or until it has been draining for DRAIN_LIMIT.
    """
    if org_settings(conn, org_id)["mode"] == CONTINUOUS:
        return SCHEDULE
    window = open_window(conn, org_id)
    if window is None:
        return SKIP
    if once and ran_since(conn, job_name, scope_key, window["opened_at"]):
        return SKIP
    if after_drain and now - window["opened_at"] < DRAIN_LIMIT and any(waiting(conn, org_id).values()):
        return SKIP
    return RUN


def close_if_done(conn, org_id: str, now: datetime, *, has_reasoning: bool) -> dict:
    """Closes the open window once its work is done: straight away for an org with nothing to
    reason about, after reasoning has run in it, or at MAX_WINDOW regardless."""
    window = open_window(conn, org_id)
    if window is None:
        return {"closed": False}
    if not has_reasoning:
        reason = "nothing_to_reason_about"
    elif ran_since(conn, REASONING_JOB, org_id, window["opened_at"]):
        reason = "done"
    elif now - window["opened_at"] >= MAX_WINDOW:
        reason = "timed_out"
    else:
        return {"closed": False, "waiting": waiting(conn, org_id)}
    close(conn, window["id"], now, reason)
    return {"closed": True, "reason": reason, "kind": window["kind"]}


def request_refresh(conn, org_id: str, membership: dict, user_id: str, now: datetime) -> str:
    """Someone pressed Refresh analysis. Returns what happened: 'forbidden' (a member without the
    Admin's permission), 'automation_off', 'continuous' (analysis already runs every 30 minutes),
    'joined' (a window was already open) or 'opened'."""
    if not can_refresh(conn, org_id, membership):
        return "forbidden"
    row = conn.execute("SELECT automation_enabled FROM orgs WHERE id = %s", (org_id,)).fetchone()
    if not (row and row["automation_enabled"]):
        return "automation_off"
    if org_settings(conn, org_id)["mode"] == CONTINUOUS:
        return "continuous"
    opened = open_new(conn, org_id, "refresh", now, requested_by=user_id, estimate=estimate(conn, org_id))
    return "opened" if opened is not None else "joined"


def waiting(conn, org_id: str) -> dict:
    """What a window would have to read: sources not yet classified and meetings not yet processed."""
    from pmo_agents.meeting_agent.tools import MAX_PROCESS_ATTEMPTS
    from pmo_agents.project_signal_agent.tools import MAX_SCAN_ATTEMPTS
    messages = conn.execute(
        "SELECT count(*) AS n FROM inbox_messages WHERE org_id = %s AND source_state = 'current' "
        "AND access_mode <> 'revoked' AND status = 'new' AND scan_attempts < %s",
        (org_id, MAX_SCAN_ATTEMPTS)).fetchone()["n"]
    meetings = conn.execute(
        "SELECT count(*) AS n FROM meeting_records m JOIN orgs o ON o.id = m.org_id "
        "WHERE m.org_id = %s AND m.status = 'queued' AND m.process_attempts < %s AND o.meeting_analysis_enabled",
        (org_id, MAX_PROCESS_ATTEMPTS)).fetchone()["n"]
    return {"messages": int(messages), "meetings": int(meetings)}


def estimate(conn, org_id: str) -> dict:
    """A rough range for what a refresh would cost now, from what's waiting. Simulated AI costs
    nothing, and says so."""
    from pmo_agents import llm_router, portfolio_reasoning
    from pmo_agents.llm_usage import estimated_cost_usd
    w = waiting(conn, org_id)
    passes = len(portfolio_reasoning.audiences(conn, org_id))
    calls = {"classification": w["messages"], "meeting": 2 * w["meetings"], "reasoning": passes}
    total = sum(calls.values())
    if llm_router.simulated():
        return {"calls": total, "low_usd": 0.0, "high_usd": 0.0, "simulated": True, **w}
    cost = {k: n * estimated_cost_usd(*_CALL_TOKENS[k]) for k, n in calls.items()}
    high = sum(cost.values())
    # Low: half the messages turn out to be exact repeats, and only the shared reasoning pass runs.
    low = cost["classification"] / 2 + cost["meeting"] + estimated_cost_usd(*_CALL_TOKENS["reasoning"])
    return {"calls": total, "low_usd": round(min(low, high), 2), "high_usd": round(high, 2),
            "simulated": False, **w}


def time_label(at: time) -> str:
    """5:00 pm, 9:30 am (no platform-specific strftime flags)."""
    hour = at.hour % 12 or 12
    return f"{hour}:{at.minute:02d} {'am' if at.hour < 12 else 'pm'}"


def arrived_since(conn, org_id: str, since: datetime | None, viewer: str) -> int:
    """How many sources arrived after `since` that this viewer may read. Someone else's personal
    email or a channel they aren't in isn't counted: not even its volume is theirs to see."""
    if since is None:
        return 0
    from pmo_agents.source_access import can_see, message_readers
    ids = [str(r["id"]) for r in conn.execute(
        "SELECT id FROM inbox_messages WHERE org_id = %s AND source_state = 'current' AND created_at > %s",
        (org_id, since)).fetchall()]
    readers = message_readers(conn, org_id, ids)
    return sum(1 for i in ids if can_see(readers.get(i, frozenset()), viewer))


def status(conn, org_id: str, viewer: str, now: datetime | None = None) -> dict:
    """What Today shows `viewer` about analysis: the mode, when Today was last prepared, whether a
    window is running, how much they can see has arrived since, and when the next analysis is."""
    now = now or datetime.now(timezone.utc)
    s = org_settings(conn, org_id)
    running = open_window(conn, org_id)
    last = last_closed(conn, org_id)
    through = last["opened_at"] if last else None
    tz = _zone(s["timezone"])
    times = times_for(s)
    upcoming = min((latest_boundary(now, s["timezone"], at) + timedelta(days=1) for at in times), default=None)
    return {
        "mode": s["mode"], "scheduled": bool(times), "time": s["time"], "timezone": s["timezone"],
        "time_label": time_label(s["time"]),
        "schedule_label": " and ".join(time_label(t) for t in times),
        "next_label": time_label(upcoming.timetz()) if upcoming else None,
        "running": running, "analyzed_through": through.astimezone(tz) if through else None,
        "arrived_since": arrived_since(conn, org_id, through, viewer),
    }
