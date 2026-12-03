"""Deterministic, no-LLM one-line summaries for orchestration_log rows (Phase 47.5). Not a second
narrative-generation agent -- digest/agent.py already IS a working plain-English narrative
generator and is already surfaced well in Notifications; this closes a separate, narrower gap: the
Activity page (/orgs/{org_id}/activity) shows raw orchestration_log rows with no summary at all. A
plain dict/match mapping over the ~15-17 known event_type values is cheaper and more honestly
"just a summary" than a second LLM-narrated surface would be.
"""

from __future__ import annotations

_AGENT_LABELS = {
    "task_updates": "Task update scan",
    "status": "Status check",
    "risk": "Risk scan",
    "comms": "Comms draft",
    "portfolio": "Portfolio rollup",
    "intake": "Intake turn",
}

# Every event_type dispatch_specialist itself logs -- all share the same
# {agent_name, outcome, detail} shape regardless of which specialist or workflow triggered it.
_DISPATCH_EVENT_TYPES = {
    "scheduled_cycle_task_updates",
    "scheduled_cycle_status",
    "scheduled_cycle_risk",
    "scheduled_cycle_comms",
    "scheduled_cycle_comms_cadence",
    "status_query",
    "status_query_comms",
    "portfolio_view",
    "new_project_intake",
}


def _agent_label(agent_name: str) -> str:
    return _AGENT_LABELS.get(agent_name, agent_name.replace("_", " ").capitalize() if agent_name else "Agent")


def bot_label(event_type: str, routing_decision: dict) -> str:
    """Which bot/agent to show in the Activity page's new "Bot" column (per the user's own
    request to rename this page "Bot Activity" and attribute each row). For every event_type in
    _DISPATCH_EVENT_TYPES, routing_decision already carries a real agent_name (dispatch_specialist
    itself writes it) -- _agent_label handles that case correctly already, reused as-is.

    Every OTHER event_type (conflict_check, portfolio_freshness_flag, comms_missing_data,
    connector_unmapped_status, handoff_stub, the three *_escalation types, and anything unknown)
    has NO agent_name in routing_decision -- these are written directly by an individual agent's
    own tools.py rather than through dispatch_specialist, so the "which bot" answer has to be
    inferred from the event_type itself instead."""
    if event_type in _DISPATCH_EVENT_TYPES:
        return _agent_label(routing_decision.get("agent_name", ""))

    # Everything below is written directly by one specific agent's own tools.py (not through
    # dispatch_specialist), so each maps to exactly one real bot -- matching summarize_event's own
    # per-event_type knowledge just below, kept in sync with it deliberately.
    if event_type in ("comms_missing_data", "status_query_comms"):
        return _agent_label("comms")
    if event_type == "portfolio_escalation":
        return _agent_label("portfolio")
    if event_type == "risk_escalation":
        return _agent_label("risk")
    if event_type == "status_escalation":
        return _agent_label("status")
    if event_type == "handoff_stub":
        return _agent_label("intake")
    if event_type == "connector_unmapped_status":
        # Not one of the 6 specialist agents -- the connector sync process itself, a distinct
        # label rather than forcing it into an agent bucket it doesn't belong to.
        return "Connector sync"
    if event_type in ("conflict_check", "portfolio_freshness_flag"):
        # Orchestrator's own logic (resolve_conflict, check_freshness) -- not a single specialist,
        # even though conflict_check cites Status/Risk data within its own summary text.
        return "Orchestrator"

    # Anything not explicitly known -- never raise, mirrors summarize_event's own fallback style.
    return "Orchestrator"


def summarize_event(event_type: str, routing_decision: dict) -> str:
    """Pure, no DB/LLM. Falls back to a generic, still-readable sentence for any event_type not
    explicitly known here, rather than raising -- this codebase's own conservative-default pattern
    for unmapped/unknown data (mirrors status_mapping.py's own "pass through, never guess" rule)."""
    routing_decision = routing_decision or {}

    if event_type in _DISPATCH_EVENT_TYPES:
        label = _agent_label(routing_decision.get("agent_name", ""))
        outcome = routing_decision.get("outcome")
        if outcome == "dispatched":
            return f"{label} completed."
        if outcome == "skipped_not_entitled":
            return f"{label} skipped — not entitled."
        if outcome == "failed":
            return f"{label} failed: {routing_decision.get('detail') or 'an error occurred'}."
        return f"{label}: {outcome or 'unknown outcome'}."

    if event_type == "conflict_check":
        if routing_decision.get("conflict_detected"):
            return (
                f"Conflict detected between Status and Risk — status escalated to "
                f"{routing_decision.get('resolved_status', 'a higher severity')}."
            )
        return "Status and Risk agreed — no conflict this cycle."

    if event_type == "portfolio_freshness_flag":
        bucket = routing_decision.get("bucket", "stale")
        return f"Portfolio freshness check flagged a project as {bucket}."

    if event_type == "comms_missing_data":
        reason = routing_decision.get("reason") or "no source data was available"
        return f"Comms draft skipped — {reason}."

    if event_type == "connector_unmapped_status":
        statuses = ", ".join(routing_decision.get("unmapped_statuses") or [])
        return f"Connector sync saw an unrecognized status value{'s' if ',' in statuses else ''}: {statuses}."

    if event_type == "handoff_stub":
        target = routing_decision.get("target_agent", "the next agent")
        return f"Charter finalized — handoff to {target} isn't wired up yet."

    if event_type in ("portfolio_escalation", "risk_escalation", "status_escalation"):
        reason = routing_decision.get("reason") or "see details"
        return f"Escalation flagged: {reason}."

    return event_type.replace("_", " ").capitalize() + "."
