"""A read-only view of where an org stands on AI use, for the Automation page and a quiet line on Today.

Reads stored records only (job_runs, on_demand_llm_usage, the org's limits). It never calls a model and
never starts analysis. Dollar figures are estimates over the last 30 days, the same window the budget
guard uses; see docs/implementation/usage-meter-design-2026-11-12.md.
"""

from __future__ import annotations

from datetime import datetime, timezone

from pmo_agents.plan import plan_for
from pmo_agents import llm_router
from pmo_agents.config import settings
from pmo_agents.llm_usage import estimated_cost_usd
from pmo_agents.worker import limits

NEAR = 0.8

# States, in the order a page should care about them.
OFF, SIMULATED, PAUSED, NEAR_LIMIT, NORMAL, NO_LIMIT = "off", "simulated", "paused", "near", "normal", "no_limit"
LITE = "lite"

MEMBER_TEXT = {
    OFF: "AI is off here, so analysis costs nothing.",
    SIMULATED: "AI is off here, so analysis costs nothing.",
    PAUSED: "Automatic analysis is paused because the AI spending limit was reached. Reviewing and updating work by hand still works.",
    NEAR_LIMIT: "Your organization is close to its AI spending limit.",
    NORMAL: "Analysis is running normally.",
    NO_LIMIT: "Analysis is running normally.",
    LITE: "Ondatrace spends nothing on AI for this free account. Analysis happens in your Claude or ChatGPT plan.",
}


def _split_cost(conn, org_id: str, days: int) -> dict:
    """Estimated cost of background analysis and of questions asked on the website."""
    bg = conn.execute(
        "SELECT coalesce(sum((result->'llm'->>'input_tokens')::bigint), 0) AS i, "
        "coalesce(sum((result->'llm'->>'output_tokens')::bigint), 0) AS o, "
        "coalesce(sum((result->'llm'->>'web_searches')::bigint), 0) AS w "
        "FROM job_runs WHERE org_id = %s AND result ? 'llm' AND started_at > now() - (%s * interval '1 day')",
        (org_id, days),
    ).fetchone()
    od = conn.execute(
        "SELECT coalesce(sum(input_tokens), 0) AS i, coalesce(sum(output_tokens), 0) AS o, "
        "coalesce(sum(web_searches), 0) AS w FROM on_demand_llm_usage "
        "WHERE org_id = %s AND day > current_date - %s",
        (org_id, days),
    ).fetchone()
    return {
        "background_usd": estimated_cost_usd(int(bg["i"]), int(bg["o"]), int(bg["w"])),
        "website_usd": estimated_cost_usd(int(od["i"]), int(od["o"]), int(od["w"])),
    }


def snapshot(conn, org_id: str, *, can_see_money: bool, now: datetime | None = None) -> dict:
    """Where the org stands. Without `can_see_money` no dollar figure, budget or call count is returned."""
    now = now or datetime.now(timezone.utc)
    from pmo_agents.billing.lite_policy import AccountPlan
    from pmo_agents.billing.lite_store import account_plan
    if plan_for(conn, org_id).is_free:
        # Lite funds no model calls, whatever the server switches say; never imply a host quota.
        state, spend, budget, split = LITE, 0.0, None, {"background_usd": 0.0, "website_usd": 0.0}
    elif not settings.server_ai_enabled:
        state, spend, budget, split = OFF, 0.0, None, {"background_usd": 0.0, "website_usd": 0.0}
    elif llm_router.simulated():
        state, spend, budget, split = SIMULATED, 0.0, None, {"background_usd": 0.0, "website_usd": 0.0}
    else:
        split = _split_cost(conn, org_id, limits.BUDGET_DAYS)
        spend = split["background_usd"] + split["website_usd"]
        budget = limits.monthly_budget_usd(conn, org_id)
        if budget is None:
            state = NO_LIMIT
        elif spend >= budget:
            state = PAUSED
        elif spend >= NEAR * budget:
            state = NEAR_LIMIT
        else:
            state = NORMAL
    out = {
        "state": state, "message": MEMBER_TEXT[state], "days": limits.BUDGET_DAYS,
        # Today shows a line only when the person should know something.
        "show_on_today": state in (PAUSED, NEAR_LIMIT),
        "can_see_money": can_see_money,
    }
    if not can_see_money:
        return out
    out.update({
        "spend_usd": round(spend, 2), "budget_usd": budget,
        "percent": None if not budget else min(100, int(spend / budget * 100)),
        "background_usd": round(split["background_usd"], 2), "website_usd": round(split["website_usd"], 2),
        "calls_used_24h": limits.llm_calls_used(conn, org_id, now),
        "calls_limit_24h": limits.llm_call_limit(conn, org_id),
    })
    return out


_CACHE: dict[tuple[str, bool], tuple[float, dict]] = {}
_CACHE_SECONDS = 60


def cached_snapshot(conn, org_id: str, *, can_see_money: bool) -> dict:
    """For Today, which loads often: the same snapshot, reused for a minute so a page view stays cheap."""
    import time
    key, now = (org_id, can_see_money), time.monotonic()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < _CACHE_SECONDS:
        return hit[1]
    snap = snapshot(conn, org_id, can_see_money=can_see_money)
    _CACHE[key] = (now, snap)
    return snap


_NOTICES = (
    ("ai_usage_100", 1.0, "AI spending limit reached",
     "Your organization has used all of its AI spending limit over the last {days} days, so automatic analysis is "
     "paused. You can still review and update work by hand. It resumes when earlier use leaves the {days}-day "
     "window or the limit is raised."),
    ("ai_usage_80", NEAR, "AI spending is at 80% of the limit",
     "Your organization has used about 80% of its AI spending limit over the last {days} days. Automatic analysis "
     "pauses at 100%. See AI usage on the Automation page for details."),
)


def notify_thresholds(conn) -> int:
    """Create the 80 and 100 percent notices, at most once per org per 30 days for each level, however
    often this runs (and whether or not an earlier notice was read or dismissed). The text carries no
    dollar figures, because the notifications inbox is shared by every member. Returns how many were made."""
    from pmo_agents.llm_usage import usage_by_org
    if not settings.server_ai_enabled or llm_router.simulated():
        return 0
    from pmo_agents.billing.lite_policy import AccountPlan
    from pmo_agents.billing.lite_store import account_plan
    created = 0
    for row in usage_by_org(conn, days=limits.BUDGET_DAYS):
        budget = limits.monthly_budget_usd(conn, row["org_id"])
        if not budget or plan_for(conn, row["org_id"]).is_free:
            continue
        ratio = row["cost_usd"] / budget
        # The highest level reached; reaching 100 makes the 80 notice unnecessary.
        for kind, level, title, body in _NOTICES:
            if ratio < level:
                continue
            made = conn.execute(
                "INSERT INTO notifications (org_id, kind, title, body) "
                "SELECT %(org)s, %(kind)s, %(title)s, %(body)s WHERE NOT EXISTS ("
                "  SELECT 1 FROM notifications WHERE org_id = %(org)s AND kind = %(kind)s "
                "  AND created_at > now() - (%(days)s * interval '1 day')) RETURNING id",
                {"org": row["org_id"], "kind": kind, "title": title,
                 "body": body.format(days=limits.BUDGET_DAYS), "days": limits.BUDGET_DAYS},
            ).fetchone()
            created += 1 if made else 0
            break
    return created
