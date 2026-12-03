"""Deterministic routing/sequencing/conflict-resolution logic -- no DB, no LLM. Orchestrator is
the first agent in this suite with zero model calls of its own: classify_trigger validates
structured dict fields from a code-level caller (no free-text/NLP trigger source exists yet, since
no connectors are wired up), and resolve_conflict must apply one fixed rule consistently -- the doc
itself says this agent does not own conflict-resolution POLICY design in isolation, so a model call
here would reintroduce exactly the case-by-case variance the doc prohibits.
"""

from __future__ import annotations

from datetime import date, datetime

from pmo_agents.portfolio_agent.aggregation import DEFAULT_THRESHOLDS as _STALENESS_DEFAULTS
from pmo_agents.portfolio_agent.aggregation import classify_project_staleness

_REQUIRED_FIELDS = {
    "new_project": ("org_id", "stakeholder_message"),
    "scheduled_cycle": ("org_id",),
    "status_query": ("org_id", "project_id"),
    "portfolio_view": ("org_id",),
}


def classify_trigger(event: dict) -> str:
    """Validates a structured event dict, returning its trigger_type. Deliberately no
    "escalation" trigger type -- escalation isn't an independent async event in this pass (no
    poller exists); Orchestrator reacts synchronously to a specialist's own return value within
    the same call that just produced it, see agent.py's _should_dispatch_comms."""
    trigger_type = event.get("trigger_type")
    if trigger_type not in _REQUIRED_FIELDS:
        raise ValueError(f"unknown or missing trigger_type: {trigger_type!r}")
    missing = [f for f in _REQUIRED_FIELDS[trigger_type] if not event.get(f)]
    if missing:
        raise ValueError(f"{trigger_type} event missing required field(s): {missing}")
    return trigger_type


def check_freshness(status_row: dict | None, now: date | datetime, config: dict) -> tuple[bool, dict]:
    """Reuse by import from Portfolio Agent's own classify_project_staleness rather than a second
    hand-rolled staleness definition -- a real drift risk otherwise, since the two agents could
    legitimately disagree about whether the same project is stale. Orchestrator becomes the second
    consumer of that function, same cross-agent-reuse norm as Risk reusing Status's tools."""
    merged = {**_STALENESS_DEFAULTS, **config}
    bucket, meta = classify_project_staleness(status_row, now, merged)
    return bucket != "stale_no_recent_data", {"bucket": bucket, **meta}


_STATUS_RANK = {"on_track": 0, "insufficient_data": 1, "at_risk": 1, "off_track": 2}
_SEVERITY_RANK = {"critical": 2, "high": 1}

DEFAULT_CONFLICT_CONFIG = {
    "override_severities": ["high", "critical"],
    "severity_floor": {"critical": "off_track", "high": "at_risk"},
}


def resolve_conflict(status_result: dict, open_risks: list[dict], config: dict) -> dict:
    """The one fixed conflict-resolution rule: a new-this-cycle open risk (open_risks entries must
    already be tagged "is_new": bool by the caller -- see tools.fetch_open_high_severity_risks) with
    severity in override_severities can raise the effective status via severity_floor, but never
    lower it below what Status itself already said. A previously-known high-severity risk isn't a
    "conflict" -- Status already had the chance to reflect it; only genuinely new risk information
    can trigger a reconciliation. Returns a uniform shape (based_on always present) whether or not
    a conflict actually fired, so callers/tests don't need to branch on shape.

    A new, customer_facing risk ALSO triggers this override regardless of severity
    (PM-interview-calibrated, 2026-09-01: customer impact dominates real triage/escalation
    judgment, above severity or blocking impact) -- no new config key needed, since a driving
    risk's severity that isn't a key in severity_floor (e.g. "low"/"medium") already falls through
    to severity_floor's default "at_risk", which is exactly the right floor for this case.
    """
    merged = {**DEFAULT_CONFLICT_CONFIG, **config}
    override_severities = set(merged["override_severities"])
    severity_floor = merged["severity_floor"]

    raw_status = status_result["overall_status"]
    triggering = [
        r for r in open_risks
        if r.get("is_new") and (r.get("severity") in override_severities or r.get("customer_facing"))
    ]

    if not triggering:
        return {
            "conflict_detected": False,
            "resolved_status": raw_status,
            "raw_status": raw_status,
            "resolution_reason": None,
            "based_on": {"status_report_id": status_result.get("status_report_id"), "risk_ids": []},
        }

    # Deterministic tie-break: most severe first, then risk_key ascending.
    driving = sorted(
        triggering, key=lambda r: (-_SEVERITY_RANK.get(r["severity"], 0), r["risk_key"])
    )[0]
    floor_status = severity_floor.get(driving["severity"], "at_risk")
    resolved_status = (
        raw_status if _STATUS_RANK.get(raw_status, 0) >= _STATUS_RANK.get(floor_status, 0) else floor_status
    )
    conflict_detected = resolved_status != raw_status

    return {
        "conflict_detected": conflict_detected,
        "resolved_status": resolved_status,
        "raw_status": raw_status,
        "resolution_reason": (
            f"Risk {driving['risk_key']} (severity={driving['severity']}"
            f"{', customer-facing' if driving.get('customer_facing') else ''}, new this cycle) "
            f"overrides status '{raw_status}' -> '{resolved_status}'"
        )
        if conflict_detected
        else None,
        "based_on": {
            "status_report_id": status_result.get("status_report_id"),
            "risk_ids": [r["id"] for r in triggering],
        },
    }
