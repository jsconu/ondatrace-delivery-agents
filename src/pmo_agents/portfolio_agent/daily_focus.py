"""Daily Focus (Phase 47.3): a deterministic, no-DB/no-LLM synthesis of the single most
actionable thing per top-attention project. Deliberately reuses only already-computed,
already-trusted fields (Portfolio Agent's own attention_needed ranking, Risk/Issue's own
suggested_action text, pending-review counts) rather than adding a new LLM-narrated surface --
staying consistent with this product's "deterministic before LLM" credibility story (Phase 46).
"""

from __future__ import annotations

_SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def compute_daily_focus(
    attention_needed: list[dict],
    open_risks_by_project: dict,
    open_issues_by_project: dict,
    pending_task_updates_by_project: dict,
    pending_milestone_changes_by_project: dict,
    max_items: int = 5,
) -> list[dict]:
    """Pure, no DB/LLM. Takes attention_needed's own top max_items (already ranked by Portfolio
    Agent's rank_attention_needed) and, per project, surfaces the single most actionable thing:
    the highest-severity open risk/issue's suggested_action (risk and issue candidates are pooled
    and ranked together -- severity means the same thing on both tables since Phase 25's split),
    else a pending-review count, else the attention_needed reason itself verbatim.

    Returns [{"project_id", "project_name", "headline", "action_text"}, ...] in attention_needed's
    own priority order. "headline" is why the project was flagged at all (the LLM-authored
    reason_summary if Portfolio Agent supplied one, else the top computed reason); "action_text"
    is the concrete next step, via the three-tier fallback above.
    """
    focus_items = []
    for entry in attention_needed[:max_items]:
        pid = entry["project_id"]
        reasons = entry.get("reasons") or []
        headline = entry.get("reason_summary") or (reasons[0] if reasons else "Needs a look.")

        pooled = [
            (r.get("severity"), r.get("suggested_action"), r.get("risk_description"))
            for r in open_risks_by_project.get(pid, [])
        ] + [
            (i.get("severity"), i.get("suggested_action"), i.get("issue_description"))
            for i in open_issues_by_project.get(pid, [])
        ]

        action_text = None
        if pooled:
            severity, suggested_action, description = min(
                pooled, key=lambda c: _SEVERITY_RANK.get(c[0], 99)
            )
            action_text = suggested_action or description

        if action_text is None:
            pending_updates = len(pending_task_updates_by_project.get(pid, []))
            pending_changes = len(pending_milestone_changes_by_project.get(pid, []))
            parts = []
            if pending_updates:
                parts.append(f"{pending_updates} task update(s)")
            if pending_changes:
                parts.append(f"{pending_changes} milestone change request(s)")
            if parts:
                action_text = " and ".join(parts) + " waiting on your approval."

        if action_text is None:
            action_text = reasons[0] if reasons else "Take a look at this project."

        focus_items.append(
            {
                "project_id": pid,
                "project_name": entry.get("project_name", pid),
                "headline": headline,
                "action_text": action_text,
            }
        )
    return focus_items
