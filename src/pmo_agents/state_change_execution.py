"""The typed execution path for an accepted state_change_proposal (ADR-0003 step 5, ADR-0004).

Accepting a proposal is a human judgment; this module is what turns that judgment into verified
project state, and only for proposal shapes it knows how to apply safely:

    target_type  field_name                                   effect
    task         status | owner | due_date | planned_start_date   updates that task field
    project      target_completion_date                            updates the verified target date
    task         create                                          creates a native task
    execution_relationship create                                    confirms a project link
    risk         create                                          opens a risk_register row
    issue        create                                          opens an issue_log row

Anything else is accepted as a recorded judgment only (applied=False), exactly as before this module
existed -- a generic review form must never become a back door around action_policy.

Acceptance and application happen in one step, so a proposal can never be marked accepted without its
change landing, or land without being marked accepted. A task-field proposal whose task has changed
since it was proposed is refused (StaleProposalError) and stays open, rather than overwriting newer
state with a change made against an older picture.

Risks and issues created here are keyed `proposal:<proposal id>`. They come from a person accepting
evidence, not from a detector, so risk_agent's detector-silence handling leaves them alone
(PROPOSAL_KEY_PREFIX).
"""

from __future__ import annotations

from datetime import date

from pmo_agents.action_policy import ActionDisposition, ActionKind, decide_action
from pmo_agents.risk_agent.tools import (
    PROPOSAL_KEY_PREFIX, upsert_issue_from_candidate, upsert_risk_from_candidate,
)
from pmo_agents.schedule.sources import record_message_sources
from pmo_agents.source_access import evidence_is_org_readable, release_own_evidence
from pmo_agents.schedule.tools import create_task
from pmo_agents.state_change_proposals import review_state_change_proposal

TASK_FIELDS = ("status", "owner", "due_date", "planned_start_date")
PROJECT_FIELDS = ("target_completion_date",)
_DATE_FIELDS = ("due_date", "planned_start_date")
TASK_STATUS_VALUES = ("not_started", "in_progress", "blocked", "done", "cancelled")
SEVERITIES = ("low", "medium", "high", "critical")


class StaleProposalError(Exception):
    """The proposal's target changed after it was proposed; it was not applied and stays open."""


class InvalidProposalError(Exception):
    """The proposal cannot be applied as written (unknown task, bad value); it stays open."""


def _serialize(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _parse_date(value) -> date | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise InvalidProposalError(f"not an ISO date: {value!r}") from exc


def _evidence_note(conn, proposal: dict) -> str:
    """A quote for the task's change history, which everyone on the project sees. Only from evidence
    the whole organization may read: a quote from someone's own email or meeting would put its text
    in front of people who can't open it."""
    refs = proposal.get("evidence_refs") or []
    if not evidence_is_org_readable(conn, str(proposal["org_id"]), refs):
        return ""
    excerpts = [ref.get("excerpt") for ref in refs if ref.get("excerpt")]
    return f" Evidence: \"{excerpts[0]}\"" if excerpts else ""


def _apply_task_field(conn, proposal: dict, reviewed_by: str) -> dict:
    field = proposal["field_name"]
    task = conn.execute(
        f"SELECT id, {field} FROM tasks WHERE id = %s AND project_id = %s FOR UPDATE",  # field is whitelisted
        (proposal["target_id"], proposal["project_id"]),
    ).fetchone()
    if task is None:
        raise InvalidProposalError("the task no longer exists in this project")
    if _serialize(task[field]) != proposal["current_value"]:
        raise StaleProposalError("the task has changed since this was proposed; review it again")

    new_value = proposal["proposed_value"]
    if field == "status" and new_value not in TASK_STATUS_VALUES:
        raise InvalidProposalError(f"invalid status {new_value!r}")
    parsed = _parse_date(new_value) if field in _DATE_FIELDS else new_value
    conn.execute(f"UPDATE tasks SET {field} = %s WHERE id = %s", (parsed, task["id"]))
    # Recorded in task_update_log as well, so task history and the digests see a change from any
    # source the same way.
    conn.execute(
        "INSERT INTO task_update_log (project_id, task_id, field, previous_value, new_value, rationale, "
        "status, reviewed_by, reviewed_at) VALUES (%s, %s, %s, %s, %s, %s, 'approved', %s, now())",
        (
            proposal["project_id"], task["id"], field, proposal["current_value"], _serialize(parsed),
            proposal["rationale"] + _evidence_note(conn, proposal), reviewed_by,
        ),
    )
    record_message_sources(conn, str(proposal["org_id"]), str(task["id"]), proposal.get("evidence_refs"), [field])
    return {"task_id": str(task["id"])}



def _apply_project_field(conn, proposal: dict, reviewed_by: str) -> dict:
    """Apply the one project-level field with a typed authority path in this slice.

    The stale-value guard mirrors task updates: accepting evidence gathered against an older project
    date never overwrites a newer human/project-system value.
    """
    field = proposal["field_name"]
    project = conn.execute(
        f"SELECT id, {field} FROM projects WHERE id = %s AND org_id = %s FOR UPDATE",  # whitelisted
        (proposal["project_id"], proposal["org_id"]),
    ).fetchone()
    if project is None:
        raise InvalidProposalError("the project no longer exists in this organization")
    if _serialize(project[field]) != proposal["current_value"]:
        raise StaleProposalError("the project has changed since this was proposed; review it again")

    parsed = _parse_date(proposal["proposed_value"])
    conn.execute(f"UPDATE projects SET {field} = %s WHERE id = %s", (parsed, project["id"]))
    return {"project_id": str(project["id"]), field: _serialize(parsed)}


def _apply_task_create(conn, proposal: dict, reviewed_by: str) -> dict:
    value = proposal["proposed_value"] or {}
    title = (value.get("title") or "").strip()
    if not title:
        raise InvalidProposalError("a new task needs a title")
    status = value.get("status") or "not_started"
    if status not in TASK_STATUS_VALUES:
        raise InvalidProposalError(f"invalid status {status!r}")
    task_id = create_task(
        conn, str(proposal["project_id"]), title, owner=value.get("owner") or None, status=status,
        due_date=_parse_date(value.get("due_date")), from_suggestion=True,
    )
    record_message_sources(
        conn, str(proposal["org_id"]), task_id, proposal.get("evidence_refs"),
        [f for f in ("title", "owner", "status", "due_date") if value.get(f)],
    )
    return {"task_id": task_id}


def _apply_risk_or_issue_create(conn, proposal: dict, reviewed_by: str) -> dict:
    value = proposal["proposed_value"] or {}
    if value.get("severity") not in SEVERITIES:
        raise InvalidProposalError(f"invalid severity {value.get('severity')!r}")
    candidate = {
        "risk_description": value.get("description") or proposal["rationale"],
        "category": value.get("category") or "reported",
        "severity": value["severity"],
        # The project fact is shared; the accepter's own sources behind it aren't (source_access).
        "evidence": release_own_evidence(conn, str(proposal["org_id"]), proposal.get("evidence_refs"),
                                         proposal["accepted_by_user_id"], str(proposal["id"]))
        if proposal.get("accepted_by_user_id") else proposal.get("evidence_refs") or [],
        "customer_facing": bool(value.get("customer_facing", False)),
    }
    key = f"{PROPOSAL_KEY_PREFIX}{proposal['id']}"
    upsert = upsert_risk_from_candidate if proposal["target_type"] == "risk" else upsert_issue_from_candidate
    row_id = upsert(conn, str(proposal["project_id"]), key, candidate, value.get("suggested_action"))
    return {f"{proposal['target_type']}_id": row_id, "key": key}


def _handler_for(proposal: dict):
    target, field = proposal["target_type"], proposal["field_name"]
    if proposal.get("project_id") is None:
        return None
    if target == "industry_impact" and field == "create" and proposal.get("target_id"):
        from pmo_agents.portfolio_intelligence.industry_graph import confirm_impact
        return confirm_impact
    if target == "execution_relationship" and field == "create" and proposal.get("target_id"):
        from pmo_agents.portfolio_intelligence.execution_graph import confirm_relationship
        return confirm_relationship
    if target == "task" and field in TASK_FIELDS and proposal.get("target_id"):
        return _apply_task_field
    if target == "project" and field in PROJECT_FIELDS:
        return _apply_project_field
    if target == "task" and field == "create":
        return _apply_task_create
    if target in ("risk", "issue") and field == "create":
        return _apply_risk_or_issue_create
    return None


def accept_state_change_proposal(
    conn, org_id: str, proposal_id: str, *, reviewed_by: str, review_reason: str | None = None,
    accepted_by_user_id: str | None = None,
) -> dict:
    """Accept an open proposal and, when it is a shape listed in the module docstring, apply it.

    Returns {"applied": bool, ...}. Raises ValueError if the proposal is not open in this org,
    StaleProposalError / InvalidProposalError if it cannot be applied (nothing is written and the
    proposal stays open). Runs in a savepoint so a failure leaves no partial write behind."""
    with conn.transaction():
        # Use the portfolio refresh lock before taking proposal/graph row locks. Confirmation
        # refreshes propagation; matching the worker's lock order avoids a review/refresh deadlock.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ('portfolio-findings:' + org_id,))
        proposal = conn.execute(
            "SELECT * FROM state_change_proposals WHERE id = %s AND org_id = %s AND status = 'open' FOR UPDATE",
            (proposal_id, org_id),
        ).fetchone()
        if proposal is None:
            raise ValueError("proposal not found or is no longer open")
        proposal = {**dict(proposal), "accepted_by_user_id": accepted_by_user_id}

        handler = _handler_for(proposal)
        result: dict = {"applied": False}
        if handler is not None:
            # A human accepting it is exactly the review this policy requires; the check is here so a
            # future policy that forbids a kind outright is honoured by this path too.
            policy = decide_action(ActionKind.VERIFIED_STATE_CHANGE)
            if policy.disposition == ActionDisposition.FORBIDDEN:
                raise InvalidProposalError(policy.reason)
            result = {"applied": True, **handler(conn, proposal, reviewed_by)}

        review_state_change_proposal(
            conn, proposal_id, status="accepted", reviewed_by=reviewed_by, review_reason=review_reason,
        )
        if result['applied'] and (
            (proposal['target_type'] == 'task' and proposal['field_name'] in TASK_FIELDS)
            or (proposal['target_type'] == 'project' and proposal['field_name'] in PROJECT_FIELDS)
        ):
            from pmo_agents.portfolio_intelligence.decision_diffusion import record_applied_change, refresh_decision_impacts
            record_applied_change(conn, proposal, reviewed_by, review_reason)
            refresh_decision_impacts(conn, org_id)
        if proposal["target_type"] in ("execution_relationship", "industry_impact"):
            from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
            refresh_cross_project_findings(conn, org_id, discover=False)
    return result
