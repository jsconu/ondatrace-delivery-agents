"""Durable audit trail for assistant (MCP) tool calls.

One row in mcp_audit_events per call, whatever happened to it: success, a validation error, a denial
(not signed in, read-only grant, organization not enabled), a failure, a rate-limit or a replayed duplicate.
Each row names the grant and person that made the call, the organization, the tool, how long it took and,
when the call created one, the proposal.

What is deliberately NOT stored: the arguments, the result, source text, tokens or error messages. The
arguments appear only as an HMAC (`args_hash`) of their canonical JSON, keyed with a server-side secret, so
an investigator can tell that two calls were identical, or that a retry repeated a failed call, without the
audit trail becoming a second copy of confidential content.

Most rows use an independent connection, so a call that fails, is rejected or rolls back still leaves its trace.
Replay-guarded mutations use a savepoint and write the audit on the same outer transaction: a failed mutation rolls
back to its savepoint before its failure audit, while a successful mutation commits together with its duplicate marker.
If that audit cannot be saved, the guarded mutation rolls back and the caller receives an error. The table is append-only (migration 148); only retention and deleting an
organization remove rows, and deleting a person or grant clears the link to them but keeps the event, which is
how subject-rights deletion works here (docs/implementation/mcp-audit-quota-rollout-runbook.md).

Nothing here decides who may read events. Callers (webapp/routes/mcp_audit.py) require an organization admin
for their own organization, or an operator.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import timedelta

from pmo_agents.config import settings

OUTCOMES = ("success", "rejected", "denied", "failed", "rate_limited", "replayed")
MAX_PAGE = 200


def _key() -> bytes:
    secret = settings.mcp_audit_salt or settings.encryption_key or "ondatrace-local-development"
    return hashlib.sha256(b"ondatrace-mcp-audit-v1|" + secret.encode()).digest()


def args_hash(tool: str, arguments: dict) -> str:
    """Keyed hash of a call's canonical arguments. Same tool and arguments always give the same value, in
    any process; different tools never collide on identical arguments."""
    canonical = json.dumps({"tool": tool, "arguments": arguments}, sort_keys=True, separators=(",", ":"),
                           default=str, ensure_ascii=True)
    return hmac.new(_key(), canonical.encode(), hashlib.sha256).hexdigest()


def _uuid_or_none(value) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        return None


def record(conn, *, request_id: str, transport: str, tool: str, outcome: str, latency_ms: int,
           org_id: str | None = None, user_id: str | None = None, grant_id: str | None = None,
           arguments_hash: str | None = None, error_category: str | None = None,
           proposal_id: str | None = None, quota_rule: str | None = None) -> None:
    if outcome not in OUTCOMES:
        raise ValueError(f"Unknown audit outcome {outcome!r}")
    user_id, org_id, grant_id = _uuid_or_none(user_id), _uuid_or_none(org_id), _uuid_or_none(grant_id)
    conn.execute(
        "INSERT INTO mcp_audit_events (request_id, transport, grant_id, user_id, org_id, tool, args_hash, outcome, "
        "error_category, latency_ms, proposal_id, is_retry, quota_rule) "
        "SELECT %(request_id)s, %(transport)s, %(grant_id)s, %(user_id)s, %(org_id)s, %(tool)s, %(args_hash)s, "
        "%(outcome)s, %(error_category)s, %(latency_ms)s, %(proposal_id)s, "
        "(%(args_hash)s::text IS NOT NULL AND %(user_id)s::uuid IS NOT NULL AND EXISTS ("
        "  SELECT 1 FROM mcp_audit_events p WHERE p.user_id = %(user_id)s::uuid "
        "  AND p.org_id IS NOT DISTINCT FROM %(org_id)s::uuid AND p.tool = %(tool)s "
        "  AND p.args_hash = %(args_hash)s AND p.occurred_at > now() - interval '1 hour')), %(quota_rule)s",
        {"request_id": request_id, "transport": transport, "grant_id": grant_id, "user_id": user_id,
         "org_id": org_id, "tool": tool, "args_hash": arguments_hash, "outcome": outcome,
         "error_category": error_category, "latency_ms": max(0, int(latency_ms)),
         "proposal_id": _uuid_or_none(proposal_id), "quota_rule": quota_rule},
    )


def recently_succeeded(conn, *, user_id: str, org_id: str, tool: str, arguments_hash: str,
                       within: timedelta) -> bool:
    """Did this person already make this exact call successfully a moment ago? (replay guard)"""
    return conn.execute(
        "SELECT 1 FROM mcp_audit_events WHERE user_id = %s AND org_id = %s AND tool = %s AND args_hash = %s "
        "AND outcome = 'success' AND occurred_at > now() - %s LIMIT 1",
        (user_id, org_id, tool, arguments_hash, within),
    ).fetchone() is not None


def successful_request(conn, *, user_id: str, org_id: str, tool: str, request_id: str, within: timedelta):
    """First successful payload bound to a client request ID in the advertised retry window.

    The audit keeps only a keyed hash. Its minimum retention exceeds this window, and guarded writes
    commit with their audit under the same advisory lock. Failed/denied attempts do not bind an ID.
    """
    return conn.execute(
        "SELECT args_hash FROM mcp_audit_events WHERE user_id=%s AND org_id=%s AND tool=%s "
        "AND request_id=%s AND outcome='success' AND occurred_at > now() - %s ORDER BY id LIMIT 1",
        (user_id, org_id, tool, request_id, within),
    ).fetchone()


def list_events(conn, *, org_id: str | None = None, grant_id: str | None = None, user_id: str | None = None,
                tool: str | None = None, outcome: str | None = None, before_id: int | None = None,
                limit: int = 100) -> list[dict]:
    """Newest first. Always pass org_id for an organization admin so one organization never sees another's
    events; only an operator may omit it. Each row carries who (email, assistant name) but no arguments."""
    where, args = [], []
    for column, value in (("e.org_id", org_id), ("e.grant_id", grant_id), ("e.user_id", user_id),
                          ("e.tool", tool), ("e.outcome", outcome)):
        if value:
            where.append(f"{column} = %s")
            args.append(value)
    if before_id:
        where.append("e.id < %s")
        args.append(before_id)
    args.append(max(1, min(int(limit), MAX_PAGE)))
    rows = conn.execute(
        "SELECT e.id, e.occurred_at, e.request_id, e.transport, e.grant_id, e.user_id, e.org_id, e.tool, e.outcome, "
        "e.error_category, e.latency_ms, e.proposal_id, e.is_retry, e.quota_rule, left(e.args_hash, 12) AS args_hash, "
        "u.email AS user_email, c.client_info->>'client_name' AS assistant "
        "FROM mcp_audit_events e LEFT JOIN users u ON u.id = e.user_id "
        "LEFT JOIN mcp_grants g ON g.id = e.grant_id LEFT JOIN mcp_clients c ON c.client_id = g.client_id "
        + ("WHERE " + " AND ".join(where) + " " if where else "")
        + "ORDER BY e.id DESC LIMIT %s",
        args,
    ).fetchall()
    from pmo_agents.mcp_auth import display_client_name  # self-chosen names: no hidden or layout characters on screen
    return [{**dict(r), "assistant": display_client_name(r["assistant"]) if r["assistant"] else None} for r in rows]


# Per organization, within ANOMALY_WINDOW: how many events of an outcome mean something is wrong.
ANOMALY_WINDOW = timedelta(minutes=30)
ANOMALY_THRESHOLDS = {"rate_limited": 10, "denied": 20, "failed": 5}
_ANOMALY_TEXT = {
    "rate_limited": "An assistant connected to {org} keeps hitting its usage limits; it may be stuck in a loop.",
    "denied": "Assistant requests for {org} are being refused over and over (permissions or sign-in).",
    "failed": "Assistant tool calls for {org} are failing.",
}


def find_anomalies(conn) -> list[str]:
    """Plain-language problems for the site-health alert (site_health.py): loops, repeated refusals, failing tools.
    The wording never includes counts, people or arguments, so an ongoing problem produces one alert, not one every
    check."""
    rows = conn.execute(
        "SELECT o.name, e.outcome, count(*) AS n FROM mcp_audit_events e JOIN orgs o ON o.id = e.org_id "
        "WHERE e.occurred_at > now() - %s AND e.outcome = ANY(%s) GROUP BY o.name, e.outcome ORDER BY o.name, e.outcome",
        (ANOMALY_WINDOW, list(ANOMALY_THRESHOLDS)),
    ).fetchall()
    return [_ANOMALY_TEXT[r["outcome"]].format(org=r["name"]) for r in rows if r["n"] >= ANOMALY_THRESHOLDS[r["outcome"]]]


def prune(conn) -> int:
    """Delete events older than the retention period (a maintenance chore). Returns rows deleted."""
    return conn.execute(
        "DELETE FROM mcp_audit_events WHERE occurred_at < now() - make_interval(days => %s)",
        (max(30, int(settings.mcp_audit_retention_days)),),
    ).rowcount


def erase_person(conn, user_id: str) -> int:
    """Subject-rights request: delete every event that names this person. Deleting the person's account
    instead clears the link and keeps the event; use this when the events themselves must go."""
    return conn.execute("DELETE FROM mcp_audit_events WHERE user_id = %s", (user_id,)).rowcount
