"""Approve or decline a proposed change from an assistant's card, when the person chose to allow it.

Everything else an assistant can do only adds input; deciding is the one action with consequences, so it is held to
more than the other writes:

- It needs the separate `decide` permission, which the person ticks on the approval page (off unless they do) and
  which exists only while `MCP_DECIDE_ENABLED` is on for the deployment.
- The tool is marked for the card alone (`visibility: ["app"]`), so a host that honors it never offers it to the
  model. A host that ignores that hint could still let the model call it, which is why the checks below do not
  trust the caller: the same rules as the web page apply, one decision per proposal, and every outcome is audited
  under the person's grant.
- Rules are exactly the web Today page's: the person must be able to see the proposal, a leader who does not run the
  project may not confirm it, and the change is applied (or recorded as a judgment only) by the same typed path.
"""
from __future__ import annotations

from pmo_agents.portfolio_intelligence import item_actions
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.state_change_execution import (
    InvalidProposalError, StaleProposalError, accept_state_change_proposal,
)
from pmo_agents.state_change_proposals import review_state_change_proposal

DECISIONS = {"accept": "accepted", "reject": "rejected", "defer": "deferred"}
REASON = "Decided from the Ondatrace card in an assistant."
_DONE = {"accepted": "Approved.", "rejected": "Declined.", "deferred": "Set aside for later."}


def decide_proposal(conn, org_id: str, viewer_user_id: str, proposal_id: str, decision: str) -> dict:
    status = DECISIONS.get(decision)
    if status is None:
        return {"error": "decision must be accept, reject or defer."}
    # Seen only through the same visibility rule as reading; anything else looks like "no such proposal".
    if not AttentionView.for_member(conn, org_id, viewer_user_id).can_see("proposal", proposal_id):
        return {"error": "No such proposal in this organization."}
    row = conn.execute("SELECT * FROM state_change_proposals WHERE id = %s AND org_id = %s",
                       (proposal_id, org_id)).fetchone()
    if row is None:
        return {"error": "No such proposal in this organization."}
    if row["status"] != "open":
        return {"error": "This proposal was already decided. Refresh to see its current state."}
    person = conn.execute("SELECT email FROM users WHERE id = %s", (viewer_user_id,)).fetchone()
    if person is None:
        return {"error": "No such proposal in this organization."}
    if status == "accepted" and row["target_type"] == "project" and row["field_name"] == "target_completion_date":
        from pmo_agents.mcp_schedule import managed_project
        if not managed_project(conn, org_id, viewer_user_id, row["project_id"], lock=True):
            return {"error": "Only the assigned project manager can save this forecast."}
    if status == "accepted" and item_actions.leads_without_managing(
            conn, org_id, viewer_user_id, [str(row["project_id"])] if row["project_id"] else []):
        return {"error": "Only the project's manager confirms this. Open it in Ondatrace to acknowledge or escalate it."}
    try:
        if status == "accepted":
            result = accept_state_change_proposal(
                conn, org_id, proposal_id, reviewed_by=person["email"], review_reason=REASON,
                accepted_by_user_id=viewer_user_id)
        else:
            result = review_state_change_proposal(
                conn, proposal_id, status=status, reviewed_by=person["email"], review_reason=REASON)
    except (StaleProposalError, InvalidProposalError, ValueError) as exc:
        return {"error": f"That change was not applied: {exc}"}
    from pmo_agents.analytics.tools import record_pilot_event
    record_pilot_event(conn, org_id=org_id, user_id=viewer_user_id, event_name="attention_proposal_reviewed",
                       entity_type="state_change_proposal", entity_id=proposal_id,
                       metadata={"status": status, "via": "assistant_card"})
    applied = bool(isinstance(result, dict) and result.get("applied"))
    return {"proposal_id": proposal_id, "status": status, "applied": applied,
            "message": _DONE[status] + (" The change is now in the project." if applied else "")}
