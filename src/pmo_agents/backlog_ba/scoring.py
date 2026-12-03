"""Deterministic, config-driven prioritization scoring — no LLM involved. Per doc 07's explicit
"must be explainable, not vibes-based" requirement, `score_priority` is never exposed as an LLM
tool; the model's job is only to help estimate the *input dimensions* (value, urgency, etc.) from
an item's description where a human hasn't supplied them.
"""

from __future__ import annotations

DEFAULT_EFFORT_WEIGHTS = {"XS": 1, "S": 2, "M": 3, "L": 5, "XL": 8, "unestimated": 8}
DEFAULT_VALUE_EFFORT_WEIGHTS = {"dependency_urgency_weight": 0.5}
DEFAULT_WSJF_WEIGHTS = {
    "business_value_weight": 1.0,
    "time_criticality_weight": 1.0,
    "risk_reduction_weight": 1.0,
}

# Neutral fallbacks so the function never raises on partial input — supplying real numbers is the
# LLM's job via create_or_update_item, not this function's.
_DEFAULT_VALUE_SCORE = 3
_DEFAULT_URGENCY = 1


def score_priority(raw_inputs: dict, config: dict) -> tuple[float, dict]:
    """Pure, no DB. raw_inputs: {"effort_estimate": "XS".."XL"|"unestimated"|None,
    "value_score": int|None (1-5), "dependency_urgency": int|None (1-5),
    "time_criticality": int|None (1-5, WSJF only),
    "risk_reduction_opportunity_enablement": int|None (1-5, WSJF only)}.
    config: {"method": "value_effort"|"wsjf", "effort_weights": {...}, "value_effort": {...},
    "wsjf": {...}} (any of the weight dicts may be partial — merged over the defaults above).

    Returns (priority_score, priority_inputs) where priority_inputs is the FULL dict meant to be
    persisted verbatim to backlog_items.priority_inputs, so the score is reproducible offline from
    stored data alone with no re-query needed.
    """
    method = config.get("method", "value_effort")
    effort_weights = {**DEFAULT_EFFORT_WEIGHTS, **config.get("effort_weights", {})}
    effort_estimate = raw_inputs.get("effort_estimate") or "unestimated"
    effort_numeric = effort_weights.get(effort_estimate, effort_weights["unestimated"])

    value_score = raw_inputs.get("value_score")
    if value_score is None:
        value_score = _DEFAULT_VALUE_SCORE

    if method == "wsjf":
        weights = {**DEFAULT_WSJF_WEIGHTS, **config.get("wsjf", {})}
        time_criticality = raw_inputs.get("time_criticality")
        if time_criticality is None:
            time_criticality = _DEFAULT_URGENCY
        risk_reduction = raw_inputs.get("risk_reduction_opportunity_enablement")
        if risk_reduction is None:
            risk_reduction = _DEFAULT_URGENCY

        cost_of_delay = (
            weights["business_value_weight"] * value_score
            + weights["time_criticality_weight"] * time_criticality
            + weights["risk_reduction_weight"] * risk_reduction
        )
        score = cost_of_delay / effort_numeric
        priority_inputs = {
            "method": "wsjf",
            "effort_estimate": effort_estimate,
            "effort_numeric": effort_numeric,
            "value_score": value_score,
            "time_criticality": time_criticality,
            "risk_reduction_opportunity_enablement": risk_reduction,
            "cost_of_delay": cost_of_delay,
            "weights": weights,
        }
        customer_facing = bool(raw_inputs.get("customer_facing"))
        customer_facing_multiplier = config.get("customer_facing_multiplier", 1.5)
        if customer_facing:
            score *= customer_facing_multiplier
        priority_inputs["customer_facing"] = customer_facing
        priority_inputs["customer_facing_multiplier"] = customer_facing_multiplier if customer_facing else 1.0
        return score, priority_inputs

    # method == "value_effort"
    weights = {**DEFAULT_VALUE_EFFORT_WEIGHTS, **config.get("value_effort", {})}
    dependency_urgency = raw_inputs.get("dependency_urgency")
    if dependency_urgency is None:
        dependency_urgency = _DEFAULT_URGENCY

    score = (value_score + weights["dependency_urgency_weight"] * dependency_urgency) / effort_numeric
    priority_inputs = {
        "method": "value_effort",
        "effort_estimate": effort_estimate,
        "effort_numeric": effort_numeric,
        "value_score": value_score,
        "dependency_urgency": dependency_urgency,
        "weights": weights,
    }
    customer_facing = bool(raw_inputs.get("customer_facing"))
    customer_facing_multiplier = config.get("customer_facing_multiplier", 1.5)
    if customer_facing:
        score *= customer_facing_multiplier
    priority_inputs["customer_facing"] = customer_facing
    priority_inputs["customer_facing_multiplier"] = customer_facing_multiplier if customer_facing else 1.0
    return score, priority_inputs
