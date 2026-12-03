"""Summarize exported pilot observations with unknowns and cohort coverage explicit."""
from __future__ import annotations

from collections import Counter
import math
from statistics import median

from .cadence import instant


def report(data):
    start, end = instant(data["start"]), instant(data["end"])
    if end <= start:
        raise ValueError("Pilot window must be positive")
    latest = {}
    for row in data.get("reviews", []):
        at = instant(row["recorded_at"])
        if not start <= at < end:
            continue
        if row["assessment"] not in {"useful", "not_useful", "uncertain"}:
            raise ValueError("Invalid assessment")
        if row.get("follow_through", "pending") not in {"pending", "helped", "no_change", "worse"}:
            raise ValueError("Invalid follow-through")
        seconds = row.get("review_seconds")
        if seconds is not None and (type(seconds) is not int or not 0 <= seconds <= 86400):
            raise ValueError("Invalid review time")
        key = (row["person_id"], row["item_type"], row["item_id"])
        previous = latest.get(key)
        if previous is None or (at, str(row["id"])) > (instant(previous["recorded_at"]), str(previous["id"])):
            latest[key] = row
    rows = list(latest.values())
    # Unique item denominator prevents a shared alert's five reviewers counting as five useful alerts.
    by_item = {}
    for row in rows:
        by_item.setdefault((row["item_type"], row["item_id"]), []).append(row)
    useful = sum(any(r["assessment"] == "useful" for r in items) for items in by_item.values())
    mixed = sum(len({r["assessment"] for r in items}) > 1 for items in by_item.values())
    times = [r["review_seconds"] for r in rows if r.get("review_seconds") is not None]
    outcomes = Counter(r.get("follow_through", "pending") for r in rows)
    costs = data.get("costs", {})
    for value in costs.values():
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value) or value < 0):
            raise ValueError("Costs must be nonnegative or unknown")
    ai = costs.get("estimated_ai_usd")
    required_costs = {"estimated_ai_usd", "infrastructure_usd", "support_usd", "setup_usd"}
    all_in = sum(costs.values()) if required_costs <= set(costs) and all(v is not None for v in costs.values()) else None
    coverage = data.get("coverage", {})
    matched = coverage.get("matched_workload") is True and coverage.get("complete_review_capture") is True
    denominator = useful if matched and useful else None
    verified_actions = {r["action_id"] for r in data.get("actions", [])
                        if r.get("completed_at") and start <= instant(r["completed_at"]) < end
                        and r.get("verified_at") and start <= instant(r["verified_at"]) < end
                        and instant(r["verified_at"]) >= instant(r["completed_at"])
                        and r.get("verification_evidence_id")}
    baseline = data.get("baseline")
    comparison = None
    if baseline and matched and baseline.get("matched_workload") is True:
        base_seconds = baseline.get("review_seconds")
        if base_seconds is not None and coverage.get("complete_time_capture") is True and len(times) == len(rows) and rows:
            if base_seconds < 0:
                raise ValueError("Baseline time cannot be negative")
            comparison = {"reported_review_seconds_difference": base_seconds - sum(times),
                          "causal_savings_established": False}
    return {"kind": "pilot-value-report", "data_kind": data.get("data_kind", "operator export"),
            "start": data["start"], "end": data["end"], "reviewed_person_item_pairs": len(rows),
            "unique_reviewed_items": len(by_item), "unique_items_with_useful_feedback": useful,
            "items_with_disagreeing_feedback": mixed, "assessment_counts": dict(Counter(r["assessment"] for r in rows)),
            "measured_review_seconds": sum(times) if times else None,
            "median_review_seconds": median(times) if times else None, "reviews_missing_time": len(rows) - len(times),
            "self_reported_follow_through": dict(outcomes), "evidence_attested_completed_actions": len(verified_actions),
            "costs": costs, "all_in_cost_usd": all_in,
            "estimated_ai_cost_per_useful_item_usd": ai / denominator if ai is not None and denominator else None,
            "all_in_cost_per_useful_item_usd": all_in / denominator if all_in is not None and denominator else None,
            "denominator_eligible": matched, "coverage": coverage, "baseline_comparison": comparison,
            "limitations": ["Usefulness and follow-through are self-reported; no correctness or causality is inferred.",
                            "Latest person/item assessments are deduplicated; measured time is latest-review time, not total historical effort.",
                            "Cost per useful item is withheld unless workload and review coverage are explicitly attested.",
                            "Verification timestamps and evidence IDs are operator attestations, not validation of an external action.",
                            "Unknown infrastructure, setup or support costs prevent an all-in cost claim."]}


def export_db(conn, org_id, start, end):
    """Operator-only READ ONLY transaction; no source text or public reporting endpoint.

    Caller owns the connection, begins READ ONLY before calling, and supplies actual
    cohort attestations separately. Schema does not capture action verification.
    """
    rows = conn.execute("""SELECT id, user_id AS person_id,item_type,item_id,assessment,
        review_seconds,follow_through,recorded_at FROM pilot_review_measurements
        WHERE org_id=%s AND recorded_at >= %s AND recorded_at < %s
        ORDER BY recorded_at,id""", (org_id, start, end)).fetchall()
    from pmo_agents.config import settings
    usage = conn.execute("""SELECT
        COALESCE(sum((result->'llm'->>'input_tokens')::bigint),0) AS input_tokens,
        COALESCE(sum((result->'llm'->>'output_tokens')::bigint),0) AS output_tokens,
        COALESCE(sum((result->'llm'->>'web_searches')::bigint),0) AS web_searches
        FROM job_runs WHERE org_id=%s AND started_at >= %s AND started_at < %s""",
        (org_id, start, end)).fetchone()
    # The on-demand ledger is daily. Whole UTC-day windows are required so
    # partial-day tokens are never presented as an exact matched-period total.
    if start.time().isoformat() != "00:00:00" or end.time().isoformat() != "00:00:00":
        raise ValueError("Database exports require whole UTC-day boundaries")
    direct = conn.execute("""SELECT COALESCE(sum(input_tokens),0) AS input_tokens,
        COALESCE(sum(output_tokens),0) AS output_tokens,COALESCE(sum(web_searches),0) AS web_searches
        FROM on_demand_llm_usage WHERE org_id=%s AND day >= %s AND day < %s""",
        (org_id, start.date(), end.date())).fetchone()
    ai = sum((int(r["input_tokens"]) * settings.llm_input_usd_per_million_tokens +
              int(r["output_tokens"]) * settings.llm_output_usd_per_million_tokens) / 1e6 +
             int(r["web_searches"]) * settings.web_search_usd_per_thousand / 1000 for r in (usage, direct))
    return {"start": start.isoformat(), "end": end.isoformat(), "data_kind": "operator database export",
            "reviews": [dict(r) for r in rows], "actions": [], "coverage": {},
            "costs": {"estimated_ai_usd": ai, "infrastructure_usd": None, "support_usd": None, "setup_usd": None},
            "ledger_scope": "Recorded tokens valued at configured model-equivalent rates; not vendor invoices or cache-adjusted billing."}
