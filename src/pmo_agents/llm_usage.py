"""What each org's AI use costs: the operator's view of the per-org cost of running Ondatrace.

Two sources, never double-counted:
- background jobs record their calls and tokens in job_runs.result->'llm' (CountingLLMClient);
- calls made while someone uses the website go through RecordingLLMClient, which adds them to
  on_demand_llm_usage, one row per org per day.

Dollar figures are estimates from the token counts, the web searches and the prices in settings.
Clients convert model-tier and prompt-cache charges to standard-model-equivalent tokens before
recording them. Those equivalent tokens are priced here; raw cache counters are diagnostic only.
"""

from __future__ import annotations

import logging
from datetime import date

from pmo_agents.config import settings
from pmo_agents.server_ai import ServerAIDisabledError, require_server_ai
from pmo_agents.llm_client import LLMClient, LLMTurnResult

log = logging.getLogger(__name__)


class AIUsageLimitError(Exception):
    """An expected pause, with a message safe to show to a website user."""


class AIBudgetReachedError(AIUsageLimitError):
    def __init__(self):
        super().__init__("Your organization's AI spending limit has been reached. Ask an operator to raise it, or wait for earlier usage to leave the 30-day window. You can still review and update work manually.")


def check_on_demand_budget(org_id: str) -> None:
    """Check independently of the page transaction; never call the vendor if this check fails."""
    require_server_ai()
    from pmo_agents.db import get_conn
    from pmo_agents.worker.limits import budget_reached
    try:
        with get_conn() as conn:
            reached = budget_reached(conn, org_id)
    except Exception as exc:
        log.exception("couldn't check AI budget for org %s", org_id)
        raise AIUsageLimitError("AI work is paused because the spending limit could not be checked. Please try again later. You can still review and update work manually.") from exc
    if reached:
        raise AIBudgetReachedError()


def ai_error_message(exc: Exception, fallback: str) -> str:
    return str(exc) if isinstance(exc, (AIUsageLimitError, ServerAIDisabledError)) else fallback


def record_on_demand(
    conn, org_id: str, input_tokens: int, output_tokens: int, day: date | None = None, web_searches: int = 0,
) -> None:
    conn.execute(
        "INSERT INTO on_demand_llm_usage (org_id, day, calls, input_tokens, output_tokens, web_searches) "
        "VALUES (%s, coalesce(%s, current_date), 1, %s, %s, %s) "
        "ON CONFLICT (org_id, day) DO UPDATE SET calls = on_demand_llm_usage.calls + 1, "
        "input_tokens = on_demand_llm_usage.input_tokens + EXCLUDED.input_tokens, "
        "output_tokens = on_demand_llm_usage.output_tokens + EXCLUDED.output_tokens, "
        "web_searches = on_demand_llm_usage.web_searches + EXCLUDED.web_searches",
        (org_id, day, input_tokens, output_tokens, web_searches),
    )


class RecordingLLMClient:
    """Wraps the website's LLM client for one org and records every call that returns. It writes on
    its own connection and commits at once, so the cost is kept even when the page's own work is
    rolled back, and a failure to record never breaks the page."""

    def __init__(self, inner: LLMClient, org_id: str, *, enforce_budget: bool = False):
        self._inner = inner
        self._org_id = org_id
        self._enforce_budget = enforce_budget

    def with_model(self, model: str) -> "RecordingLLMClient":
        from pmo_agents.llm_client import for_model
        return RecordingLLMClient(for_model(self._inner, model), self._org_id, enforce_budget=self._enforce_budget)

    def with_limits(self, max_tokens: int, cache: bool = False) -> "RecordingLLMClient":
        from pmo_agents.llm_client import for_limits
        return RecordingLLMClient(for_limits(self._inner, max_tokens, cache), self._org_id,
                                  enforce_budget=self._enforce_budget)

    def send(self, system: str, messages: list[dict], tools: list[dict]) -> LLMTurnResult:
        if self._enforce_budget:
            check_on_demand_budget(self._org_id)
        result = self._inner.send(system, messages, tools)
        try:
            from pmo_agents.db import get_conn
            with get_conn() as conn:
                record_on_demand(
                    conn, self._org_id, result.input_tokens, result.output_tokens, web_searches=result.web_searches,
                )
                conn.commit()
        except Exception:
            log.exception("couldn't record AI usage for org %s", self._org_id)
        return result


def estimated_cost_usd(input_tokens: int, output_tokens: int, web_searches: int = 0) -> float:
    return (input_tokens * settings.llm_input_usd_per_million_tokens
            + output_tokens * settings.llm_output_usd_per_million_tokens) / 1_000_000 \
        + web_searches * settings.web_search_usd_per_thousand / 1000


def cost_by_stage(usage: dict) -> list[dict]:
    """Price a meter snapshot without charging its stage breakdown a second time.

    Legacy/unlabelled usage belongs to unattributed. Costs use the same equivalent tokens as the
    overall ledger; adding raw cache counts would double-charge them.
    """
    stages = usage.get("by_stage")
    if stages is None:
        stages = {"unattributed": {k: v for k, v in usage.items() if k != "by_model"}}
    rows = []
    for name, counts in stages.items():
        cost = estimated_cost_usd(int(counts.get("input_tokens") or 0), int(counts.get("output_tokens") or 0),
                                  int(counts.get("web_searches") or 0))
        rows.append({"stage": name, **counts, "cost_usd": cost})
    return sorted(rows, key=lambda r: (-r["cost_usd"], r["stage"]))


def background_usage_by_stage(conn, org_id: str, days: int = 7) -> list[dict]:
    """Background usage only, aggregated in SQL; older runs remain visible as unattributed.

    Website calls retain their existing aggregate ledger and are not included in this breakdown.
    Missing failure/time fields on legacy rows stay unknown, rather than claiming zero.
    """
    if not 1 <= days <= 365:
        raise ValueError("Choose between 1 and 365 days.")
    rows = conn.execute(
        """
        SELECT s.key AS stage,
               sum(coalesce((s.value->>'calls')::bigint, 0)) AS calls,
               CASE WHEN bool_and(s.value ? 'failed_calls')
                    THEN sum((s.value->>'failed_calls')::bigint) END AS failed_calls,
               CASE WHEN bool_and(s.value ? 'elapsed_ms')
                    THEN sum((s.value->>'elapsed_ms')::numeric) END AS elapsed_ms,
               sum(coalesce((s.value->>'input_tokens')::bigint, 0)) AS input_tokens,
               sum(coalesce((s.value->>'output_tokens')::bigint, 0)) AS output_tokens,
               sum(coalesce((s.value->>'web_searches')::bigint, 0)) AS web_searches,
               sum(coalesce((s.value->>'cache_read_tokens')::bigint, 0)) AS cache_read_tokens,
               sum(coalesce((s.value->>'cache_write_tokens')::bigint, 0)) AS cache_write_tokens
        FROM job_runs r
        CROSS JOIN LATERAL jsonb_each(coalesce(r.result->'llm'->'by_stage',
             jsonb_build_object('unattributed', r.result->'llm'))) s
        WHERE r.org_id = %s AND r.result ? 'llm'
          AND r.started_at > now() - (%s * interval '1 day')
        GROUP BY s.key
        """, (org_id, days),
    ).fetchall()
    return cost_by_stage({"by_stage": {r["stage"]: {k: v for k, v in dict(r).items() if k != "stage"}
                                      for r in rows}})


def usage_by_org(conn, days: int = 30, org_id: str | None = None) -> list[dict]:
    """Every org's AI use over the last `days` days (or one org's), costliest first: background and
    on-demand calls, tokens, web searches, estimated cost, the average per day, and what a 30-day
    month costs at that rate -- the number to price a pilot against."""
    rows = conn.execute(
        """
        WITH background AS (
            SELECT org_id, sum(coalesce((result->'llm'->>'calls')::bigint, 0)) AS calls,
                   sum(coalesce((result->'llm'->>'input_tokens')::bigint, 0)) AS input_tokens,
                   sum(coalesce((result->'llm'->>'output_tokens')::bigint, 0)) AS output_tokens,
                   sum(coalesce((result->'llm'->>'web_searches')::bigint, 0)) AS web_searches
            FROM job_runs
            WHERE org_id IS NOT NULL AND result ? 'llm' AND started_at > now() - (%(days)s * interval '1 day')
            GROUP BY org_id
        ), on_demand AS (
            SELECT org_id, sum(calls) AS calls, sum(input_tokens) AS input_tokens,
                   sum(output_tokens) AS output_tokens, sum(web_searches) AS web_searches
            FROM on_demand_llm_usage WHERE day > current_date - %(days)s
            GROUP BY org_id
        )
        SELECT o.id::text AS org_id, o.name, o.is_pilot, o.automation_enabled,
               coalesce(b.calls, 0) AS background_calls, coalesce(d.calls, 0) AS on_demand_calls,
               coalesce(b.input_tokens, 0) + coalesce(d.input_tokens, 0) AS input_tokens,
               coalesce(b.output_tokens, 0) + coalesce(d.output_tokens, 0) AS output_tokens,
               coalesce(b.web_searches, 0) + coalesce(d.web_searches, 0) AS web_searches
        FROM orgs o
        LEFT JOIN background b ON b.org_id = o.id
        LEFT JOIN on_demand d ON d.org_id = o.id
        WHERE %(org_id)s::uuid IS NULL OR o.id = %(org_id)s::uuid
        """,
        {"days": days, "org_id": org_id},
    ).fetchall()
    out = []
    for r in rows:
        cost = estimated_cost_usd(int(r["input_tokens"]), int(r["output_tokens"]), int(r["web_searches"]))
        out.append({**dict(r), "cost_usd": cost, "cost_per_day_usd": cost / days, "cost_per_month_usd": cost / days * 30})
    return sorted(out, key=lambda r: (-r["cost_usd"], r["name"]))


def job_cost(conn, org_id: str, job_names: list[str], days: int = 30) -> dict:
    """What some of an org's background jobs cost over the last `days` days: how many runs, web
    searches and the estimated cost. The Industry watch page shows its weekly checks' cost with it."""
    row = conn.execute(
        "SELECT count(*) AS runs, "
        "  coalesce(sum((result->'llm'->>'input_tokens')::bigint), 0) AS input_tokens, "
        "  coalesce(sum((result->'llm'->>'output_tokens')::bigint), 0) AS output_tokens, "
        "  coalesce(sum((result->'llm'->>'web_searches')::bigint), 0) AS web_searches "
        "FROM job_runs WHERE org_id = %s AND job_name = ANY(%s) AND result ? 'llm' "
        "AND started_at > now() - (%s * interval '1 day')",
        (org_id, job_names, days),
    ).fetchone()
    return {
        "runs": int(row["runs"]), "web_searches": int(row["web_searches"]),
        "cost_usd": estimated_cost_usd(int(row["input_tokens"]), int(row["output_tokens"]), int(row["web_searches"])),
    }
