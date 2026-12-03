"""Whether a fresh portfolio rollup says anything the last saved report did not.

Used by the background worker to skip the LLM call and the write when nothing material changed.
Skipping matters for more than cost: an unchanged rollup saved again would be the deterministic-only
version, overwriting the LLM-written risk themes and attention summaries of the report it replaces
with plain defaults.

The comparison is between the fresh DETERMINISTIC result and the last saved report: how many
projects sit in each health bucket, which projects need attention and how badly, which risk groups
exist and how severe, and the budget rollup. Pure functions; `now` is a parameter.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

# Like a status report, a rollup is saved at least this often even when unchanged, so the newest
# report is never old enough to look abandoned.
HEARTBEAT_DAYS = 7


def _bucket_counts(portfolio_health: dict) -> dict:
    return {k: v["count"] for k, v in portfolio_health.items() if isinstance(v, dict) and "count" in v}


def _attention(items: list[dict]) -> list[tuple]:
    return [(str(a["project_id"]), round(float(a["score"]), 4)) for a in items]


def _risk_groups(groups: list[dict]) -> set[tuple]:
    return {(g["group_key"], g["severity"]) for g in groups}


def _normalized(value) -> str:
    """JSON round trip, so a fresh value with dates or UUIDs compares equal to its stored form."""
    return json.dumps(value, sort_keys=True, default=str)


def material_changes(
    prior_report: dict | None, portfolio_health: dict, attention_needed: list[dict], risk_groups: list[dict],
    budget_rollup: dict, now: datetime,
) -> list[str]:
    """Reasons the fresh rollup should be saved. Empty means nothing material changed and no
    heartbeat is due, so the caller can skip the LLM and the write."""
    if prior_report is None:
        return ["first report"]

    reasons: list[str] = []
    if _bucket_counts(portfolio_health) != _bucket_counts(prior_report["portfolio_health"] or {}):
        reasons.append("project health changed")
    if _attention(attention_needed) != _attention(prior_report["attention_needed"] or []):
        reasons.append("attention ranking changed")
    if _risk_groups(risk_groups) != _risk_groups(prior_report["top_risks"] or []):
        reasons.append("top risks changed")
    if _normalized(budget_rollup) != _normalized(prior_report["budget_rollup"] or {}):
        reasons.append("budget changed")

    age = now - prior_report["created_at"]
    if age >= timedelta(days=HEARTBEAT_DAYS):
        reasons.append(f"heartbeat (last report {age.days} days ago)")
    return reasons
