"""Deterministic portfolio rollup math — no DB, no LLM. Mirrors Status Agent's classify_status():
computed before the LLM runs, never LLM-exposed. `portfolio_health` is a structural guarantee (not
a hope) that counts sum back to the input, since every project is bucketed into exactly one of 5
buckets by construction.
"""

from __future__ import annotations

from datetime import date, datetime

BUCKETS = ("on_track", "at_risk", "off_track", "insufficient_data", "stale_no_recent_data")

DEFAULT_THRESHOLDS = {
    "status_staleness_days": 14,
    "severity_weights": {
        "off_track": 30, "at_risk": 15, "insufficient_data": 10,
        "stale_no_recent_data": 20, "on_track": 0,
    },
    "high_severity_risk_weight": 8,
    "medium_severity_risk_weight": 3,
    "high_severity_issue_weight": 8,
    "medium_severity_issue_weight": 3,
    "trend_flat_epsilon": 5,
}


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    return value


def classify_project_staleness(status_row: dict | None, now: date | datetime, config: dict) -> tuple[str, dict]:
    """No status_reports row ever, or older than status_staleness_days -> "stale_no_recent_data"
    (a genuinely distinct bucket from Status Agent's own "insufficient_data" -- that means Status
    Agent ran and found too little signal; this means Status Agent didn't run recently at all).
    Otherwise passes through Status Agent's own overall_status verbatim."""
    now_date = _as_date(now)
    if status_row is None:
        return "stale_no_recent_data", {"reason": "no_status_report_ever"}

    created_at = _as_date(status_row.get("created_at"))
    age_days = (now_date - created_at).days if created_at else None
    if age_days is None or age_days > config["status_staleness_days"]:
        return "stale_no_recent_data", {"reason": "status_report_stale", "age_days": age_days}

    return status_row["overall_status"], {"age_days": age_days}


def compute_portfolio_health(project_buckets: dict[str, str]) -> dict:
    """All 5 buckets always present (0 if none). total_projects equals the sum of the 5 counts
    BY CONSTRUCTION -- this is what makes "every numeric claim reproducible by summing" structural."""
    counts = {b: 0 for b in BUCKETS}
    for bucket in project_buckets.values():
        counts[bucket] += 1
    total = len(project_buckets)
    health = {
        b: {"count": counts[b], "pct": (counts[b] / total) if total else 0.0} for b in BUCKETS
    }
    health["total_projects"] = total
    return health


def score_project_for_attention(
    bucket: str, meta: dict, open_risks: list[dict], config: dict, open_issues: list[dict] | None = None,
) -> tuple[float, list[str]]:
    """Fully computed, human-readable reasons list satisfies "specific reason, not just 'at_risk'"
    with zero LLM involvement. `open_issues` is a separate, optional parameter (default None -> [])
    rather than merged into `open_risks` -- issues and risks get their own weight config and their
    own reason line, since blending them under "risk(s)" wording would misdescribe an issue
    (PM-interview-calibrated split, 2026-09-01) -- every existing 4-positional-arg call site keeps
    working unchanged."""
    open_issues = open_issues or []
    weights = config["severity_weights"]
    score = weights.get(bucket, 0)
    reasons = []

    if bucket == "stale_no_recent_data":
        if meta.get("reason") == "no_status_report_ever":
            reasons.append(f"no status report has ever been run for this project (weight {score})")
        else:
            reasons.append(f"no recent status update in {meta.get('age_days')} days (weight {score})")
    elif score > 0:
        reasons.append(f"{bucket} (weight {score})")

    high_count = sum(1 for r in open_risks if r.get("severity") in ("high", "critical"))
    if high_count:
        increment = config["high_severity_risk_weight"] * high_count
        score += increment
        reasons.append(f"{high_count} open high-severity risk(s) (+{increment})")

    medium_count = sum(1 for r in open_risks if r.get("severity") == "medium")
    if medium_count:
        increment = config["medium_severity_risk_weight"] * medium_count
        score += increment
        reasons.append(f"{medium_count} open medium-severity risk(s) (+{increment})")

    high_issue_count = sum(1 for i in open_issues if i.get("severity") in ("high", "critical"))
    if high_issue_count:
        increment = config.get("high_severity_issue_weight", 8) * high_issue_count
        score += increment
        reasons.append(f"{high_issue_count} open high-severity issue(s) (+{increment})")

    medium_issue_count = sum(1 for i in open_issues if i.get("severity") == "medium")
    if medium_issue_count:
        increment = config.get("medium_severity_issue_weight", 3) * medium_issue_count
        score += increment
        reasons.append(f"{medium_issue_count} open medium-severity issue(s) (+{increment})")

    return score, reasons


def rank_attention_needed(
    scores_by_project: dict[str, tuple[float, list[str]]], project_names: dict[str, str], config: dict
) -> list[dict]:
    """Sorted desc by score, tie-broken by project_id ascending for full determinism. A config
    weight change must measurably reorder two projects whose relative score depends on it."""
    ordered = sorted(scores_by_project.keys(), key=lambda pid: (-scores_by_project[pid][0], pid))
    return [
        {
            "project_id": pid,
            "project_name": project_names.get(pid, pid),
            "score": scores_by_project[pid][0],
            "reasons": scores_by_project[pid][1],
        }
        for pid in ordered
    ]


def compute_budget_rollup(
    spend_batch: dict[str, dict], budget_amounts: dict[str, float | None], project_names: dict,
) -> dict:
    """Real implementation (Phase 37) -- replaces the former zero-argument stub in place. `spend_batch`
    comes from budget.tools.fetch_actual_spend_batch, `budget_amounts` from
    budget.tools.fetch_budget_amounts_batch. available=False ONLY when NO project in the org has
    either a budget_amount or any real spend recorded -- the genuine "nothing to compute" case,
    matching Status Agent's own "never guess absence of signal" principle."""
    project_ids = set(spend_batch.keys()) | set(budget_amounts.keys())

    has_any_data = any(budget_amounts.get(pid) is not None for pid in project_ids) or any(
        spend_batch.get(pid, {}).get("total_spend", 0) for pid in project_ids
    )
    if not has_any_data:
        return {
            "available": False,
            "reason": "No active project has a budget or recorded spend yet.",
        }

    projects = []
    total_budget = 0.0
    total_spend = 0.0
    any_budget_set = False
    for pid in sorted(project_ids):
        budget = budget_amounts.get(pid)
        spend = spend_batch.get(pid, {}).get("total_spend", 0.0)
        total_spend += spend
        row = {
            "project_id": pid,
            "project_name": project_names.get(pid, pid),
            "budget_amount": budget,
            "total_spend": spend,
        }
        if budget is not None:
            any_budget_set = True
            total_budget += budget
            row["pct_used"] = (spend / budget) if budget else None
            row["status"] = "over_budget" if spend > budget else "under_budget"
        else:
            row["pct_used"] = None
            row["status"] = "no_target"
        projects.append(row)

    return {
        "available": True,
        "projects": projects,
        "total_budget": total_budget if any_budget_set else None,
        "total_spend": total_spend,
    }


def _weighted_health_score(health: dict, severity_weights: dict) -> float:
    return sum(health.get(b, {}).get("count", 0) * severity_weights.get(b, 0) for b in BUCKETS)


def compute_trend(current_health: dict, prior_report: dict | None, config: dict) -> str:
    """"baseline" for an org's first-ever rollup (no prior report to compare against) -- same
    "don't guess when there's nothing to compare against" reasoning as Status Agent's
    insufficient_data value. Otherwise compares a weighted health score (lower = healthier)
    against the prior report's, with trend_flat_epsilon absorbing single-project noise."""
    if prior_report is None:
        return "baseline"

    weights = config["severity_weights"]
    current_score = _weighted_health_score(current_health, weights)
    prior_health = prior_report.get("portfolio_health") or {}
    prior_score = _weighted_health_score(prior_health, weights)

    diff = current_score - prior_score
    epsilon = config["trend_flat_epsilon"]
    if diff < -epsilon:
        return "improving"
    if diff > epsilon:
        return "degrading"
    return "flat"
