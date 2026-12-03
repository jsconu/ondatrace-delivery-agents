"""Limits on how much an assistant may do, shared by every web instance and worker.

Every tool call is counted against several budgets before any work happens, with one atomic upsert each into
mcp_quota_counters (a fixed time window per row). Postgres serializes concurrent increments of one row, so any
number of processes together cannot exceed a cap, and nothing lives in process memory.

Budgets are keyed by person and organization, not by token: reconnecting or refreshing an assistant gets a new
token but the same person, so it does not reset anything, and two people in one organization never share a
personal budget. The per-connection (grant) budget only catches a runaway loop on one assistant.

- read tools: per person per minute and per hour.
- suggest tools: per person per hour (WRITES_PER_HOUR in mcp_server.py, the old 30/hour limit, now shared across
  instances), a hard per-person daily anti-loop cap, a per-tool hourly budget, and a per-organization hourly cap.
- everything: per connection per minute and per organization per hour.

Attempts are counted, not just successes, including calls this module rejects. A looping assistant therefore
stays blocked instead of retrying its way back in, and a rejected call never reaches a database read or a model.
A person who hits an hourly cap and keeps retrying can also use up their daily one; that is intended.

A fixed window can let up to twice a cap through across a window boundary. The caps are anti-loop guards, not
billing meters, so that is accepted (docs/implementation/mcp-audit-quota-rollout-runbook.md).

Callers get `retry_after_seconds` (when every exceeded window has reset) and, once any budget is 80% used, a
plain-language usage notice so an assistant can slow down before it is cut off.
"""
from __future__ import annotations

from dataclasses import dataclass

SOFT_WARNING_AT = 0.8


@dataclass(frozen=True)
class Rule:
    name: str
    subject: str          # "user", "org" or "grant"
    window_seconds: int
    limit: int
    kind: str = "any"     # "read", "write" or "any"
    tool: str | None = None


WRITES_PER_HOUR = 30      # kept in step with mcp_server.WRITES_PER_HOUR by build_rules
WRITES_PER_DAY = 150

# Hourly budgets for individual suggest tools. Each is also inside the person's overall hourly write cap.
TOOL_WRITES_PER_HOUR = {
    "add_signal": 20, "submit_host_evidence": 15, "delete_host_evidence": 15, "propose_change": 20, "schedule_review": 20, "rate_item": 30, "create_project": 5,
    "create_support_case": 5, "add_support_case_detail": 10, "prepare_portfolio_review": 5,
    "claim_triage_updates": 10, "submit_triage_result": 10, "read_triage_chunk": 30,
    "submit_portfolio_findings": 10,
}


def build_rules(writes_per_hour: int = WRITES_PER_HOUR) -> tuple[Rule, ...]:
    return (
        Rule("user_reads_minute", "user", 60, 60, "read"),
        Rule("user_reads_hour", "user", 3600, 600, "read"),
        Rule("user_writes_hour", "user", 3600, writes_per_hour, "write"),
        Rule("user_writes_day", "user", 86400, WRITES_PER_DAY, "write"),
        Rule("org_writes_hour", "org", 3600, 300, "write"),
        Rule("connection_calls_minute", "grant", 60, 90),
        Rule("org_calls_hour", "org", 3600, 6000),
        *(Rule(f"tool_{tool}_hour", "user", 3600, limit, "write", tool)
          for tool, limit in TOOL_WRITES_PER_HOUR.items()),
    )


@dataclass(frozen=True)
class Decision:
    allowed: bool
    rule: str | None = None
    limit: int | None = None
    retry_after_seconds: int = 0
    warning: str | None = None
    message: str | None = None


def _applies(rule: Rule, kind: str, tool: str) -> bool:
    return (rule.kind in ("any", kind)) and (rule.tool is None or rule.tool == tool)


def _plain_window(seconds: int) -> str:
    return {60: "minute", 3600: "hour", 86400: "day"}.get(seconds, f"{seconds} seconds")


def charge(conn, *, user_id: str, org_id: str, grant_id: str | None, tool: str, kind: str,
           writes_per_hour: int = WRITES_PER_HOUR) -> Decision:
    """Count this call against every budget that covers it and say whether it may proceed. `kind` is "read" or
    "write". The caller must commit `conn` straight away: the counts have to survive whatever the call does."""
    exceeded: list[tuple[Rule, int]] = []
    tightest: tuple[float, Rule, int, int] | None = None
    for rule in build_rules(writes_per_hour):
        if not _applies(rule, kind, tool):
            continue
        subject = {"user": user_id, "org": org_id, "grant": grant_id or user_id}[rule.subject]
        row = conn.execute(
            "INSERT INTO mcp_quota_counters (subject, rule, window_start, attempts) "
            "VALUES (%(s)s, %(r)s, to_timestamp(floor(extract(epoch FROM now()) / %(w)s) * %(w)s), 1) "
            "ON CONFLICT (subject, rule, window_start) DO UPDATE SET attempts = mcp_quota_counters.attempts + 1 "
            "RETURNING attempts, ceil(extract(epoch FROM (window_start + make_interval(secs => %(w)s) - now()))) "
            "AS reset_in",
            {"s": (f"user:{org_id}:{subject}" if rule.subject == "user" else
                   f"grant:{org_id}:{subject}" if rule.subject == "grant" and grant_id is None else
                   f"{rule.subject}:{subject}"), "r": rule.name, "w": rule.window_seconds},
        ).fetchone()
        used, reset_in = int(row["attempts"]), max(1, int(row["reset_in"]))
        if used > rule.limit:
            exceeded.append((rule, reset_in))
        else:
            ratio = used / rule.limit
            if tightest is None or ratio > tightest[0]:
                tightest = (ratio, rule, used, reset_in)
    if exceeded:
        # Report the rule that clears last: retrying sooner would only be refused again.
        rule, reset_in = max(exceeded, key=lambda item: item[1])
        return Decision(
            False, rule.name, rule.limit, reset_in,
            message=(f"Ondatrace allows {rule.limit} {'changes' if rule.kind == 'write' else 'requests'} per "
                     f"{_plain_window(rule.window_seconds)} here for an assistant, and that is used up. "
                     f"Try again in {_fmt_wait(reset_in)}."),
        )
    warning = None
    if tightest and tightest[0] >= SOFT_WARNING_AT:
        _, rule, used, reset_in = tightest
        warning = (f"{used} of {rule.limit} allowed this {_plain_window(rule.window_seconds)} used. "
                   f"Slow down; the count resets in {_fmt_wait(reset_in)}.")
    return Decision(True, warning=warning)


def _fmt_wait(seconds: int) -> str:
    if seconds < 90:
        return f"{seconds} seconds"
    if seconds < 5400:
        return f"{round(seconds / 60)} minutes"
    return f"{round(seconds / 3600)} hours"


def prune(conn) -> int:
    """Delete windows no rule can still be counting (a maintenance chore)."""
    return conn.execute("DELETE FROM mcp_quota_counters WHERE window_start < now() - interval '2 days'").rowcount
