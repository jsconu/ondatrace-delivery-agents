"""Database housekeeping that runs on a schedule, shared by the standalone scripts/ wrappers (which
an operator can still run by hand) and the background worker (pmo_agents/worker), so the worker
never has to import from scripts/ -- which is not part of the installed package.

Each function takes a connection and returns a count or result, and never commits: the caller
owns the transaction.
"""

from __future__ import annotations

from datetime import timedelta

from pmo_agents.entitlements import revoke_entitlement

# Comfortably longer than the longest configured rate-limit window (signup's 1 hour,
# webapp/rate_limit.py). A missed cleanup is a performance concern only, never a security one --
# the rate limit's correctness never depends on this having run.
RATE_LIMIT_RETENTION = timedelta(hours=2)

# How long job_runs history is kept. Long enough to investigate a recurring failure, short enough
# that a 15-minute job across many connectors does not grow the table without bound.
JOB_RUNS_RETENTION = timedelta(days=30)


def cleanup_rate_limit_attempts(conn) -> int:
    """Deletes rate_limit_attempts rows no configured window could still be counting. Returns the
    number of rows deleted."""
    result = conn.execute(
        "DELETE FROM rate_limit_attempts WHERE attempted_at < now() - %s", (RATE_LIMIT_RETENTION,)
    )
    return result.rowcount


def enforce_grace_period(conn) -> list[dict]:
    """For every org past its `legacy_grace_period_ends_at` that STILL has no `stripe_customer_id`
    (meaning nobody ever completed `/orgs/{org_id}/billing/setup`): revokes every currently-enabled
    entitlement. Returns [{"org_id", "name", "revoked_count"}, ...]."""
    rows = conn.execute(
        "SELECT id, name FROM orgs WHERE stripe_customer_id IS NULL "
        "AND legacy_grace_period_ends_at IS NOT NULL AND legacy_grace_period_ends_at < now()"
    ).fetchall()

    results = []
    for row in rows:
        org_id = str(row["id"])
        enabled = conn.execute(
            "SELECT agent_name FROM org_entitlements WHERE org_id = %s AND enabled = true",
            (org_id,),
        ).fetchall()
        for agent_row in enabled:
            revoke_entitlement(conn, org_id, agent_row["agent_name"])
        results.append({"org_id": org_id, "name": row["name"], "revoked_count": len(enabled)})

    return results


def prune_job_runs(conn) -> int:
    """Deletes job_runs history older than JOB_RUNS_RETENTION. Returns the number of rows deleted."""
    result = conn.execute("DELETE FROM job_runs WHERE started_at < now() - %s", (JOB_RUNS_RETENTION,))
    return result.rowcount
