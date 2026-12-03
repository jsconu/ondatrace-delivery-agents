"""How much LLM spending the worker allows an org.

The daily cap is on the number of LLM calls in a rolling 24 hours: the worker's own calls, counted
from what earlier runs recorded in job_runs.result["llm"], plus calls made while people use the
website (on_demand_llm_usage). Website calls are only kept per day, so they count from the start of
the UTC day the window starts in -- it errs toward stopping early, like the rest of the cap. The cap
only holds back the worker; nobody using the website is ever stopped by it.

The monthly budget is in dollars over the last 30 days. Once an org's AI use reaches it, the worker
stops starting AI work for that org (its allowance is zero and skipped runs say "budget"), and
operators are alerted (pmo_agents/worker/health.py). Work that needs no AI -- syncs, alerts, the
deterministic scans -- carries on. Raising the budget, or the 30-day window moving on, lets AI work
resume. Website calls also check this monthly budget before each model call. The daily call cap
continues to apply only to background work.

Both live in agent_config (agent_name="worker", config_key="limits"): {"llm_calls_per_24h": N,
"monthly_budget_usd": D}, as an org's own row or the global default (org_id NULL), set with
`python -m webapp.cli set-ai-limits`.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from pmo_agents import agent_config, llm_usage
from pmo_agents.config import settings

DEFAULT_LLM_CALLS_PER_24H = 200
WINDOW = timedelta(hours=24)
BUDGET_DAYS = 30


def _limits(conn, org_id: str | None) -> dict:
    """The global default with the org's own values on top, key by key, so an org given its own
    daily cap still has the default budget."""
    return {**_own_limits(conn, None), **(_own_limits(conn, org_id) if org_id is not None else {})}


def llm_call_limit(conn, org_id: str) -> int:
    return int(_limits(conn, org_id).get("llm_calls_per_24h", DEFAULT_LLM_CALLS_PER_24H))


def monthly_budget_usd(conn, org_id: str) -> float | None:
    """The org's monthly AI budget in dollars, or None when it has none."""
    budget = _limits(conn, org_id).get("monthly_budget_usd")
    return float(budget) if budget is not None else None


def set_limits(
    conn, org_id: str | None, llm_calls_per_24h: int | None = None, monthly_budget_usd: float | None = None,
    clear_budget: bool = False,
) -> dict:
    """Changes the given limits for one org (or the global default when org_id is None), keeping the
    others, and returns what is now stored."""
    current = dict(_own_limits(conn, org_id))
    if llm_calls_per_24h is not None:
        if llm_calls_per_24h < 0:
            raise ValueError("the daily call limit can't be negative")
        current["llm_calls_per_24h"] = llm_calls_per_24h
    if clear_budget:
        current.pop("monthly_budget_usd", None)
    elif monthly_budget_usd is not None:
        if monthly_budget_usd < 0:
            raise ValueError("the monthly budget cannot be negative")
        current["monthly_budget_usd"] = monthly_budget_usd
    agent_config.set_config(conn, "worker", "limits", current, org_id)
    return current


def _own_limits(conn, org_id: str | None) -> dict:
    """That row only (the org's, or the global default's), so setting one org's limit never copies
    the global default into it."""
    row = conn.execute(
        "SELECT config_value FROM agent_config WHERE agent_name = 'worker' AND config_key = 'limits' "
        "AND org_id IS NOT DISTINCT FROM %s::uuid",
        (org_id,),
    ).fetchone()
    return (row["config_value"] if row else None) or {}


def llm_calls_used(conn, org_id: str, now: datetime) -> int:
    row = conn.execute(
        "SELECT (SELECT coalesce(sum((result->'llm'->>'calls')::int), 0) FROM job_runs "
        "        WHERE org_id = %(org)s AND started_at > %(since)s) "
        "     + (SELECT coalesce(sum(calls), 0) FROM on_demand_llm_usage "
        "        WHERE org_id = %(org)s AND day >= (%(since)s AT TIME ZONE 'UTC')::date) AS used",
        {"org": org_id, "since": now - WINDOW},
    ).fetchone()
    return int(row["used"])


def budget_reached(conn, org_id: str) -> bool:
    """Whether the org's AI use over the last BUDGET_DAYS days has reached its monthly budget."""
    budget = monthly_budget_usd(conn, org_id)
    if budget is None:
        return False
    # A zero-dollar Lite budget must reject the FIRST model call, even when
    # no usage record exists yet. Do not rely on historical spend to stop it.
    if budget <= 0:
        return True
    usage = llm_usage.usage_by_org(conn, days=BUDGET_DAYS, org_id=org_id)
    return bool(usage) and usage[0]["cost_usd"] >= budget


def llm_call_allowance(conn, org_id: str, now: datetime) -> int:
    """How many more LLM calls this org may make right now (never negative); none once the monthly
    budget is reached."""
    if not settings.server_ai_enabled or budget_reached(conn, org_id):
        return 0
    return max(0, llm_call_limit(conn, org_id) - llm_calls_used(conn, org_id, now))


def skipped_for_limit(conn, org_id: str) -> dict:
    """The job_runs result for work held back by the daily limit or the monthly budget."""
    if not settings.server_ai_enabled:
        return {"skipped": "server_ai_disabled"}
    if budget_reached(conn, org_id):
        return {"skipped": "budget", "budget_usd": monthly_budget_usd(conn, org_id)}
    return {"skipped": "llm_cap", "limit": llm_call_limit(conn, org_id)}
