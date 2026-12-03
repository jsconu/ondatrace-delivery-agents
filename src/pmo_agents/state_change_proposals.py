"""DB helpers for proposed changes to verified project state.

External signals may suggest changes, but they do not directly mutate verified state. A proposal
targets one field or relationship and carries its own evidence, assumptions, uncertainty, and
time/budget/scope impact. Review can accept, reject, or defer each proposal independently.
"""

from __future__ import annotations

from datetime import date
from typing import Any


def create_state_change_proposal(
    conn,
    *,
    org_id: str,
    project_id: str | None,
    target_type: str,
    field_name: str,
    proposed_value: Any,
    rationale: str,
    inbox_message_id: str | None = None,
    target_id: str | None = None,
    current_value: Any = None,
    assumptions: list | None = None,
    evidence_refs: list | None = None,
    confidence: float | None = None,
    impact_time: dict | None = None,
    impact_budget: dict | None = None,
    impact_scope: dict | None = None,
    proposed_by: str = "agent",
) -> str:
    row = conn.execute(
        """
        INSERT INTO state_change_proposals (
          org_id, project_id, inbox_message_id, target_type, target_id, field_name,
          proposed_value, current_value, rationale, assumptions, evidence_refs, confidence,
          impact_time, impact_budget, impact_scope, proposed_by
        )
        VALUES (
          %s, %s, %s, %s, %s, %s,
          %s::jsonb, %s::jsonb, %s, %s::jsonb, %s::jsonb, %s,
          %s::jsonb, %s::jsonb, %s::jsonb, %s
        )
        RETURNING id
        """,
        (
            org_id, project_id, inbox_message_id, target_type, target_id, field_name,
            _json(proposed_value), _json(current_value), rationale,
            _json(assumptions or []), _json(evidence_refs or []), confidence,
            _json(impact_time or {}), _json(impact_budget or {}), _json(impact_scope or {}),
            proposed_by,
        ),
    ).fetchone()
    return str(row["id"])


def review_state_change_proposal(
    conn,
    proposal_id: str,
    *,
    status: str,
    reviewed_by: str,
    review_reason: str | None = None,
) -> dict:
    if status not in {"accepted", "rejected", "deferred"}:
        raise ValueError("status must be accepted, rejected, or deferred")
    with conn.transaction():
        proposal = conn.execute(
            "SELECT * FROM state_change_proposals WHERE id = %s AND status = 'open' FOR UPDATE",
            (proposal_id,),
        ).fetchone()
        if proposal is None:
            raise ValueError("proposal not found or is no longer open")
        if proposal['target_type'] == 'industry_impact':
            from pmo_agents.portfolio_intelligence.industry_graph import record_review
            record_review(conn, dict(proposal), status, reviewed_by, review_reason)
        if proposal['target_type'] == 'execution_relationship':
            from pmo_agents.portfolio_intelligence.execution_graph import record_relationship_review
            record_relationship_review(conn, dict(proposal), status, reviewed_by, review_reason)
        row = conn.execute(
            "UPDATE state_change_proposals SET status = %s, reviewed_by = %s, reviewed_at = now(), "
            "review_reason = %s WHERE id = %s RETURNING *",
            (status, reviewed_by, review_reason, proposal_id),
        ).fetchone()
    return dict(row)


def fetch_open_state_change_proposals(
    conn, org_id: str, project_id: str | None = None
) -> list[dict]:
    if project_id is None:
        rows = conn.execute(
            "SELECT * FROM state_change_proposals WHERE org_id = %s AND status = 'open' "
            "ORDER BY created_at",
            (org_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM state_change_proposals "
            "WHERE org_id = %s AND project_id = %s AND status = 'open' ORDER BY created_at",
            (org_id, project_id),
        ).fetchall()
    return [dict(r) for r in rows]


_FIELD_LABELS = {
    "status": "status", "owner": "owner", "due_date": "due date", "planned_start_date": "start date",
}

# Every field a proposal or contradiction can name, in the words a reviewer would use.
_ANY_FIELD_LABELS = {
    **_FIELD_LABELS,
    "target_completion_date": "target date", "target_date": "target date",
    "budget_estimate": "budget", "project_name": "name",
}


def field_label(field: str | None) -> str:
    """A field name as a reviewer would say it: 'target_completion_date' -> 'target date'."""
    if not field:
        return "value"
    return _ANY_FIELD_LABELS.get(field, field.replace("_", " "))


def format_value(value: Any) -> str:
    """A proposed or claimed value for display: ISO dates read 'Oct 20, 2026', None reads 'none'."""
    if value is None or value == "":
        return "none"
    text = str(value)
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return text.replace("_", " ")
    return f"{parsed.strftime('%b')} {parsed.day}, {parsed.year}"


def describe_proposal(proposal: dict) -> dict:
    """A plain-language headline and detail line for showing a proposal to a reviewer, instead of
    its raw target/field/JSON. `target_title` (the task's title, when the caller joined it) is
    optional. Shapes this does not recognize fall back to a generic description."""
    value = proposal.get("proposed_value")
    target, field = proposal.get("target_type"), proposal.get("field_name")
    if field == "create" and isinstance(value, dict):
        if target == "industry_impact":
            return {"headline": "Possible outside impact: " + proposal.get("rationale", ""),
                    "detail": "Confirm relevance to this project before propagating through confirmed project connections."}
        if target == "execution_relationship":
            return {"headline": "Possible connection: " + proposal.get("rationale", ""),
                    "detail": "Inferred from existing evidence. Confirm before using it for cross-project impact."}
        if target == "task":
            bits = [f"owner {value['owner']}" if value.get("owner") else None,
                    f"due {value['due_date']}" if value.get("due_date") else None]
            done = " (already done)" if value.get("status") == "done" else ""
            return {"headline": f"New task{done}: {value.get('title') or 'untitled'}",
                    "detail": ", ".join(b for b in bits if b) or None}
        if target in ("risk", "issue"):
            return {"headline": f"New {target} ({value.get('severity') or 'unrated'}): {value.get('description') or ''}",
                    "detail": f"Suggested action: {value['suggested_action']}" if value.get("suggested_action") else None}
    if target == "task" and field in _FIELD_LABELS:
        name = proposal.get("target_title") or "a task"
        current = str(proposal.get("current_value") or "none").replace("_", " ")
        new = str(value or "none").replace("_", " ")
        return {"headline": f"Change {name!r} {_FIELD_LABELS[field]}: {current} → {new}", "detail": None}
    if target == "project" and field:
        name = proposal.get("project_name") or "the project"
        return {"headline": _change_headline(name, field_label(field), proposal.get("current_value"), value),
                "detail": None}
    if target and field:
        return {"headline": _change_headline(f"the {target}", field_label(field), proposal.get("current_value"), value),
                "detail": None}
    return {"headline": "Proposed change", "detail": None}


def _change_headline(subject: str, label: str, current: Any, new: Any) -> str:
    if current is None or current == "":
        return f"Set {subject} {label} to {format_value(new)}"
    return f"Change {subject} {label}: {format_value(current)} → {format_value(new)}"


def _json(value: Any) -> str:
    import json
    return json.dumps(value)

