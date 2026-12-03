"""An item's own page on Today and everything done to it: accept, dismiss, snooze, reopen, choose
between contradicting values, record a decision's outcome, schedule a review. Split out of
daily_focus.py."""

from __future__ import annotations


from datetime import date, datetime, time, timezone
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from pmo_agents import analysis_window, today_scan, tool_updates, write_back
from pmo_agents.analytics.tools import record_pilot_event
from pmo_agents import mcp_schedule, jira_date_checks, calendar_invite, outside_wording, smartsheet_actions, guidance, mcp_finding_context, mcp_messages, mcp_meetings
from pmo_agents.portfolio_intelligence.decision_outcomes import record_outcome
from pmo_agents.portfolio_intelligence import calibration, personal_follow_ups, shared_follow_ups, snoozes
from pmo_agents.portfolio_intelligence.attention_view import ITEM_TYPES
from pmo_agents import result_feedback
from uuid import uuid4
from pmo_agents.state_change_execution import (
    InvalidProposalError, StaleProposalError, accept_state_change_proposal,
)
from pmo_agents.state_change_proposals import review_state_change_proposal
from webapp.auth import require_org_access
from webapp.deps import (
    get_db,
)
from webapp.org_access import attention_view
from webapp.templating import templates

from webapp.today_context import (
    add_tool_updates, can_act, org_zone,
)

router = APIRouter()

def _with_guidance(request: Request, conn, org_id: str, user: dict, item: dict) -> dict:
    scope = request.state.today_scope
    guidance.annotate(
        conn, org_id, str(user["id"]), [item],
        industry=request.state.org_membership["can_access_projects"],
        only_projects=scope["project_ids"] if scope["restricted"] else None,
    )
    return item


@router.get("/orgs/{org_id}/today/items/{item_type}/{item_id}")
def attention_item_view(
    request: Request,
    org_id: str,
    item_type: str,
    item_id: str,
    reported: str | None = None,
    pilot_saved: str | None = None,
    error: str | None = None,
    notice: str | None = None,
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    """One Today attention item in full: suggested next steps first, then the evidence behind it
    and how it was connected. Read-only; the action forms post to the same handlers as Today."""
    view = attention_view(request, conn, org_id, user)
    item = view.item(item_type, item_id)
    if item is not None and item.get("status") == "open":
        add_tool_updates(conn, org_id, user, [item])
    if item is None:
        # Missing, from another org, or hidden from this member: one page for all three, so it
        # doesn't reveal which.
        return templates.TemplateResponse(
            request, "today_item_missing.html", {"org_id": org_id, "active_nav": "today"}, status_code=404,
        )
    from pmo_agents.portfolio_intelligence import item_actions
    project_ids = [str(p["id"]) for p in item.get("projects") or [] if p.get("id")]
    shared_target = None
    if item_type == 'finding':
        shared_target = conn.execute('SELECT f.entity_type,f.entity_id FROM follow_up_reviews f JOIN portfolio_findings p '
            "ON p.org_id=f.org_id AND p.evidence_refs @> jsonb_build_array(jsonb_build_object('follow_up_review_id',f.id::text)) "
            'WHERE p.org_id=%s AND p.id=%s AND f.coordination_state IS NOT NULL', (org_id,item_id)).fetchone()
    shared_kind = shared_target['entity_type'] if shared_target else item_type
    shared_id = str(shared_target['entity_id']) if shared_target else item_id
    try:
        shared_rows = shared_follow_ups.for_item(conn, org_id, str(user['id']), shared_kind, shared_id)
    except ValueError:
        return templates.TemplateResponse(request, 'today_item_missing.html',
            {'org_id':org_id, 'active_nav':'today'}, status_code=404)
    return templates.TemplateResponse(
        request, "today_item.html",
        {
            "jira_check": jira_date_checks.comparison(conn, org_id, item) if item_type == "finding" else None,
            "message_accounts": mcp_messages.choices(conn, org_id, str(user["id"]), item_id) if item_type == "finding" else [],
            "message_sending_enabled": item_type == "finding" and mcp_messages.website_sender_allowed(conn, org_id, str(user["id"]), item_id),
            "has_smartsheet_evidence": item_type == "finding" and bool(smartsheet_actions.sources(conn,org_id,str(user["id"]),item_id)),
            "message_request_id": str(uuid4()),
            "finding_context": mcp_finding_context.lines(conn, org_id, item, timing=False) if item_type == "finding" else [],
            "calendar_invite": calendar_invite.plan(conn, org_id, str(user["id"]), item_id, item) if item_type == "finding" else None,
            "message_draft": outside_wording.message(conn, org_id, item, asking_for_date=mcp_schedule.schedule_finding(item)) if item_type == "finding" else None,
            "asking_for_date": item_type == "finding" and mcp_schedule.schedule_finding(item),
            "meeting_scheduling_enabled": item_type == "finding" and mcp_messages.website_sender_allowed(conn,org_id,str(user["id"]),item_id,require_suggest=False),
            "scheduled_meetings": mcp_meetings.recent(conn,org_id,str(user["id"]),item_id) if item_type == "finding" else [],
            "org_id": org_id, "active_nav": "today", "item": _with_guidance(request, conn, org_id, user, item),
            "error": error, "notice": notice,
            "item_actions": item_actions.history(conn, org_id, item_type, item_id),
            "disputed": bool(item_actions.disputed(conn, org_id, item_type, [item_id])),
            "leader_mode": item_actions.leads_without_managing(conn, org_id, str(user["id"]), project_ids),
            "reported": bool(reported), "report_reasons": result_feedback.REASONS,
            "pilot_saved": bool(pilot_saved),
            "pilot_measurement_enabled": bool(conn.execute('SELECT is_pilot FROM orgs WHERE id=%s',(org_id,)).fetchone()['is_pilot']),
            "pilot_measurement_request_id": str(uuid4()),
            "calibration_enabled": calibration.enabled(conn, org_id, str(user["id"])),
            "scheduled_reviews": personal_follow_ups.active_for_item(conn, org_id, str(user["id"]), item_type, item_id),
            "review_timezone": str(org_zone(conn, org_id)),
            "shared_followups": shared_rows, "shared_target": shared_target,
            "shared_recipients": shared_follow_ups.recipients(conn, org_id, str(user['id']), shared_kind, shared_id),
            "shared_completion_sources": shared_follow_ups.completion_sources(conn, org_id, str(user['id']), shared_kind, shared_id),
            "shared_request_id": str(uuid4()), "shared_actor_id": str(user['id']),
            "shared_actor_owner": bool(request.state.org_membership['is_owner']),
            "snoozed_until": view.snoozed_until(item_type, item_id), "snooze_choices": snoozes.CHOICES,
        },
    )


_UNAVAILABLE = quote("That item isn't available any more. It may have been resolved, or it isn't something you can see.")


@router.post('/orgs/{org_id}/attention/{item_type}/{item_id}/assign-follow-up')
def assign_shared_follow_up(org_id: str, item_type: str, item_id: str, owner: str = Form(...),
                           review_on: str = Form(...), note: str = Form(...), request_id: str = Form(...),
                           user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        due = datetime.combine(date.fromisoformat(review_on), time(9), org_zone(conn, org_id))
        shared_follow_ups.create(conn, org_id, str(user['id']), item_type, item_id, owner, due, note, request_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f'/orgs/{org_id}/today/items/{item_type}/{item_id}', status_code=303)


@router.post('/orgs/{org_id}/attention/shared-reviews/{review_id}/change')
def change_shared_follow_up(org_id: str, review_id: str, version: int = Form(...), action: str = Form(...),
                            note: str = Form(...), request_id: str = Form(...), owner: str = Form(''),
                            evidence_id: str = Form(''), user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        shared_follow_ups.change(conn, org_id, str(user['id']), review_id, version, action, note, request_id,
                                owner=owner or None, evidence_id=evidence_id or None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f'/orgs/{org_id}/today', status_code=303)


def _unavailable(org_id: str) -> RedirectResponse:
    return RedirectResponse(url=f"/orgs/{org_id}/today?error={_UNAVAILABLE}", status_code=303)


@router.post("/orgs/{org_id}/attention/{item_type}/{item_id}/schedule-review")
def schedule_personal_review(org_id: str, item_type: str, item_id: str, review_on: str = Form(...),
                             reason: str = Form(...), user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        review_at = datetime.combine(date.fromisoformat(review_on), time(9), org_zone(conn, org_id))
        personal_follow_ups.schedule(conn, org_id, str(user['id']), item_type, item_id, review_at, reason)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f"/orgs/{org_id}/today/items/{item_type}/{item_id}", status_code=303)


@router.post("/orgs/{org_id}/attention/reviews/refresh")
def refresh_personal_reviews(org_id: str, user=Depends(require_org_access), conn=Depends(get_db)):
    personal_follow_ups.promote_due(conn, org_id)
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/attention/reviews/{review_id}/finish")
def finish_personal_review(org_id: str, review_id: str, status: str = Form(...), note: str = Form(...),
                           user=Depends(require_org_access), conn=Depends(get_db)):
    import uuid
    try:
        personal_follow_ups.finish(conn, org_id, str(user['id']), str(uuid.UUID(review_id)), status, note)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/attention/{item_type}/{item_id}/usefulness")
def review_usefulness(org_id: str, item_type: str, item_id: str, request: Request,
                      usefulness: int = Form(...), user=Depends(require_org_access), conn=Depends(get_db)):
    item = attention_view(request, conn, org_id, user).item(item_type, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="item not found")
    try:
        calibration.record(conn, org_id, str(user["id"]), item, usefulness)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f"/orgs/{org_id}/today/items/{item_type}/{item_id}", status_code=303)


@router.post("/orgs/{org_id}/attention/calibration")
def configure_calibration(org_id: str, action: str = Form(...),
                          user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        calibration.configure(conn, org_id, str(user["id"]), action)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/attention/{item_type}/{item_id}/share")
def share_attention_item(
    org_id: str, item_type: str, item_id: str, request: Request, decision: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """The project manager shares an item's takeaway with their leaders, or keeps it, by deciding for
    the sources of their own it rests on (leader_sharing.decide). Leaders never get the quotes."""
    from pmo_agents import leader_sharing
    from pmo_agents.portfolio_intelligence.evidence_chain import source_links
    if decision not in ("share", "keep"):
        raise HTTPException(status_code=400, detail="Choose share or keep.")
    if not can_act(request, conn, org_id, item_type, item_id, user):
        return _unavailable(org_id)
    links = source_links(conn, org_id, [(item_type, str(item_id))]).get((item_type, str(item_id)), [])
    changed = leader_sharing.decide(
        conn, org_id, str(user["id"]), share=decision == "share",
        message_ids=[l.message_id for l in links if l.message_id],
        meeting_ids=[str(l.ref["meeting_id"]) for l in links if l.ref.get("meeting_id")])
    notice = ("Shared with your leaders. They see what changed, not the quotes." if decision == "share" and changed
              else "Kept to yourself." if changed else "Nothing of yours to share on that one.")
    return RedirectResponse(url=f"/orgs/{org_id}/today?notice={quote(notice)}", status_code=303)


@router.post("/orgs/{org_id}/attention/{item_type}/{item_id}/act")
def act_on_attention_item(
    org_id: str, item_type: str, item_id: str, request: Request, action: str = Form(...), reason: str = Form(""),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Acknowledge, escalate, dispute or resolve a dispute (item_actions). Recorded with who did it;
    the project manager sees it on their Today."""
    from pmo_agents.portfolio_intelligence import item_actions
    if not can_act(request, conn, org_id, item_type, item_id, user):
        return _unavailable(org_id)
    try:
        item_actions.record(conn, org_id, item_type, item_id, str(user["id"]), action, reason)
    except ValueError as exc:
        back = f"/orgs/{org_id}/today/items/{item_type}/{item_id}"
        return RedirectResponse(url=f"{back}?error={quote(str(exc))}", status_code=303)
    notice = {"acknowledge": "Marked as seen.", "escalate": "Escalated. The project manager will see it.",
              "dispute": "Disputed. It won't count as confirmed until it's resolved.",
              "resolve_dispute": "Dispute resolved."}[action]
    return RedirectResponse(url=f"/orgs/{org_id}/today/items/{item_type}/{item_id}?notice={quote(notice)}",
                            status_code=303)


@router.post("/orgs/{org_id}/attention/{item_type}/{item_id}/snooze")
def snooze_attention_item(
    org_id: str, item_type: str, item_id: str, request: Request, days: int = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Takes an item off this person's own Today until a date (snoozes.py). Everyone else still sees it."""
    item = attention_view(request, conn, org_id, user).item(item_type, item_id)
    if item is None:
        return _unavailable(org_id)
    try:
        until = snoozes.snooze(conn, org_id, str(user["id"]), item_type, item_id, days, item.get("severity"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    notice = quote(f"Snoozed until {until.strftime('%b')} {until.day}. It's under \"Snoozed by you\" at the end of Today.")
    return RedirectResponse(url=f"/orgs/{org_id}/today?notice={notice}", status_code=303)


@router.post("/orgs/{org_id}/attention/{item_type}/{item_id}/unsnooze")
def unsnooze_attention_item(
    org_id: str, item_type: str, item_id: str, back: str = Form("item"),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    import uuid
    try:
        item_id = str(uuid.UUID(item_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="not found") from None
    if item_type not in ITEM_TYPES:
        raise HTTPException(status_code=404, detail="not found")
    snoozes.unsnooze(conn, org_id, str(user["id"]), item_type, item_id)
    if back == "today":
        return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)
    return RedirectResponse(url=f"/orgs/{org_id}/today/items/{item_type}/{item_id}", status_code=303)


@router.post("/orgs/{org_id}/attention/{item_type}/{item_id}/feedback")
def report_attention_item(
    org_id: str, item_type: str, item_id: str, request: Request,
    reason: str = Form(...), note: str | None = Form(None),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """'Something wrong with this?': a member reports a finding, proposed change or decision they
    think is wrong. Only for an item they can see, like every other action on it."""
    if reason not in result_feedback.REASONS:
        raise HTTPException(status_code=400, detail="unknown reason")
    item = attention_view(request, conn, org_id, user).item(item_type, item_id)
    if item is None:
        return _unavailable(org_id)
    result_feedback.record(conn, org_id, item_type, item_id, user, reason, note, item.get("headline"))
    return RedirectResponse(url=f"/orgs/{org_id}/today/items/{item_type}/{item_id}?reported=1#report", status_code=303)


@router.post("/orgs/{org_id}/attention/claims/refresh")
def refresh_claims(org_id: str, user=Depends(require_org_access), conn=Depends(get_db)):
    from pmo_agents.portfolio_intelligence.contradictions import (
        detect_proposal_contradictions, promote_open_contradictions_to_attention,
    )
    detect_proposal_contradictions(conn, org_id)
    promote_open_contradictions_to_attention(conn, org_id)
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post('/orgs/{org_id}/attention/{item_type}/{item_id}/pilot-review')
def measure_pilot_review(
    org_id: str, item_type: str, item_id: str, request: Request,
    request_id: str = Form(...), assessment: str = Form(...),
    review_seconds: str = Form(''), follow_through: str = Form('pending'),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    from pmo_agents import pilot_measurements
    if attention_view(request,conn,org_id,user).item(item_type,item_id) is None:
        return _unavailable(org_id)
    try:
        seconds = int(review_seconds) if review_seconds.strip() else None
        pilot_measurements.record(conn,org_id,str(user['id']),item_type,item_id,request_id,
                                  assessment,seconds,follow_through)
    except ValueError as exc:
        raise HTTPException(status_code=400,detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403,detail=str(exc)) from exc
    return RedirectResponse(f'/orgs/{org_id}/today/items/{item_type}/{item_id}?pilot_saved=1#pilot-review',status_code=303)


_REFRESH_MESSAGES = {
    "automation_off": "Automatic analysis is off for this organization, so a refresh can't run. "
                      "An Owner can turn it on under Automation.",
    "continuous": "Ondatrace already analyzes every 30 minutes here, so there's nothing to refresh.",
    "joined": "An analysis is already running. Today will update when it finishes.",
    "opened": "Refreshing the analysis. Today will update within a few minutes.",
}


@router.post("/orgs/{org_id}/today/analysis/refresh")
def refresh_analysis(org_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db)):
    """Opens an analysis window now (analysis_window.py): the worker reads what's waiting and
    re-reasons within a few minutes. This is the button that spends, so Admins always may and
    members only once an Admin has allowed it."""
    from pmo_agents.config import settings
    if not settings.server_ai_enabled:
        message = "Your Claude does the analysis now. Ask it to review your projects."
        return RedirectResponse(url=f"/orgs/{org_id}/today?notice={quote(message)}", status_code=303)
    outcome = analysis_window.request_refresh(conn, org_id, request.state.org_membership, str(user["id"]),
                                              datetime.now(timezone.utc))
    if outcome == "forbidden":
        raise HTTPException(status_code=403, detail="An Admin hasn't turned on refreshes for members.")
    message = _REFRESH_MESSAGES[outcome]
    return RedirectResponse(url=f"/orgs/{org_id}/today?notice={quote(message)}", status_code=303)


@router.post("/orgs/{org_id}/today/scan")
def scan_today(org_id: str, user=Depends(require_org_access), conn=Depends(get_db)):
    """Everything Today checks, at once (pmo_agents/today_scan.py). The worker runs the same checks
    every 30 minutes; this is for when someone doesn't want to wait. No AI: in daily analysis mode
    new sources are read at the next analysis (or a refresh)."""
    result = today_scan.scan_now(conn, org_id)
    synced = result["syncs_requested"]
    message = "Scanned." + (f" Fresh data from {synced} connected tool{'s' if synced != 1 else ''} will appear within a few minutes." if synced else "")
    return RedirectResponse(url=f"/orgs/{org_id}/today?notice={quote(message)}", status_code=303)


@router.post("/orgs/{org_id}/attention/connections/refresh")
def refresh_connections(org_id: str, user=Depends(require_org_access), conn=Depends(get_db)):
    """Explicit, deterministic refresh; Today's GET stays read-only."""
    from pmo_agents.portfolio_intelligence.cross_project import refresh_cross_project_findings
    refresh_cross_project_findings(conn, org_id)
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/attention/proposals/{proposal_id}/review")
async def review_attention_proposal(
    org_id: str,
    proposal_id: str,
    request: Request,
    status: str = Form(...),
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    """Review a proposed state change directly from Today.

    Accepting goes through state_change_execution, the typed execution path: a proposal shape it
    knows (a task field, a new task, risk or issue) is applied in the same step, and anything else is
    recorded as a judgment only. This form never mutates project state itself, so it cannot become a
    back door around action policy.
    """
    if status not in {"accepted", "rejected", "deferred"}:
        raise HTTPException(status_code=400, detail="invalid review status")
    if not can_act(request, conn, org_id, "proposal", proposal_id, user):
        return _unavailable(org_id)
    row = conn.execute(
        "SELECT * FROM state_change_proposals WHERE id = %s AND org_id = %s",
        (proposal_id, org_id),
    ).fetchone()
    if row is None:
        return _unavailable(org_id)
    if status == "accepted":
        # Only the project's own manager confirms (pilot spec, "Review states").
        from pmo_agents.portfolio_intelligence import item_actions
        if item_actions.leads_without_managing(conn, org_id, str(user["id"]), [str(row["project_id"])] if row["project_id"] else []):
            message = quote("Only the project's manager confirms this. You can acknowledge or escalate it.")
            return RedirectResponse(url=f"/orgs/{org_id}/today/items/proposal/{proposal_id}?error={message}",
                                    status_code=303)
    review_reason = "Reviewed from Today attention queue."
    form = await request.form()
    # Decided before accepting: whether this person may send the change to its tool (tool_updates).
    tool_option = (tool_updates.option_for(conn, org_id, str(user["id"]), dict(row))
                   if status == "accepted" and form.get("update_tool") == "1" else None)
    if status == "accepted":
        try:
            accept_state_change_proposal(
                conn, org_id, proposal_id, reviewed_by=user["email"], review_reason=review_reason,
                accepted_by_user_id=str(user["id"]),
            )
        except (StaleProposalError, InvalidProposalError, ValueError) as exc:
            message = f"That change was not applied: {exc}"
            if isinstance(exc, StaleProposalError) and row['target_type'] == 'execution_relationship':
                message += " Choose Check for updates to refresh the evidence, then review any current connection."
            message = quote(message)
            return RedirectResponse(url=f"/orgs/{org_id}/today?error={message}", status_code=303)
        if tool_option is not None and tool_option.state == "offer":
            try:
                change = tool_updates.send(conn, org_id, user, dict(row), tool_option)
            except write_back.WriteBackError as exc:
                message = quote(f"Changed in Ondatrace, but not in {tool_option.tool}: {exc}")
                return RedirectResponse(url=f"/orgs/{org_id}/today?error={message}", status_code=303)
            return RedirectResponse(url=f"/orgs/{org_id}/today?sent={change['id']}", status_code=303)
    else:
        try:
            review_state_change_proposal(
                conn, proposal_id, status=status, reviewed_by=user["email"], review_reason=review_reason,
            )
        except ValueError as exc:
            return RedirectResponse(url=f"/orgs/{org_id}/today?error={quote(str(exc))}", status_code=303)
    record_pilot_event(
        conn, org_id=org_id, user_id=str(user["id"]),
        event_name="attention_proposal_reviewed",
        entity_type="state_change_proposal", entity_id=proposal_id,
        metadata={"status": status},
    )
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/tool-changes/{change_id}/undo")
def undo_tool_change(org_id: str, change_id: str, user=Depends(require_org_access), conn=Depends(get_db)):
    """Write the old value back to the tool, with the undoing member's own connection (write_back)."""
    try:
        change = write_back.revert_change(conn, org_id, change_id, str(user["id"]))
    except write_back.WriteBackError as exc:
        return RedirectResponse(url=f"/orgs/{org_id}/today?error={quote(str(exc))}", status_code=303)
    message = f"Undone in {change['tool'].capitalize()}: {change['record_id']} is back to how it was."
    return RedirectResponse(url=f"/orgs/{org_id}/today?notice={quote(message)}", status_code=303)


@router.post("/orgs/{org_id}/attention/findings/{finding_id}/choose")
def choose_contradiction_value(
    org_id: str, finding_id: str, request: Request, proposal_id: str = Form(...),
    user=Depends(require_org_access), conn=Depends(get_db),
):
    """Settle a contradiction by picking one source's value: accept that proposal, reject the
    competing one, and close both the contradiction and its finding. One transaction, so a
    refused accept (for example a task that changed since it was proposed) leaves everything open."""
    if not can_act(request, conn, org_id, "finding", finding_id, user):
        return _unavailable(org_id)
    detail = attention_view(request, conn, org_id, user).item("finding", finding_id)
    if detail is None or not detail.get("contradiction_id"):
        raise HTTPException(status_code=404, detail="contradiction not found")
    if detail["status"] != "open" or detail["contradiction_status"] != "open":
        raise HTTPException(status_code=409, detail="this finding has already been settled")
    if not detail.get('can_choose_value'):
        raise HTTPException(status_code=400, detail='These claims are constraints, not interchangeable proposed values.')
    claim_ids = [c["proposal_id"] for c in detail["claims"] if c["proposal_id"]]
    if proposal_id not in claim_ids:
        raise HTTPException(status_code=400, detail="that value is not one of this finding's claims")
    reason = "Chosen on the finding's detail page over a conflicting source."
    try:
        with conn.transaction():
            accept_state_change_proposal(conn, org_id, proposal_id, reviewed_by=user["email"], review_reason=reason,
                                         accepted_by_user_id=str(user["id"]))
            for other in claim_ids:
                if other != proposal_id and conn.execute(
                    "SELECT 1 FROM state_change_proposals WHERE id = %s AND status = 'open'", (other,),
                ).fetchone():
                    review_state_change_proposal(
                        conn, other, status="rejected", reviewed_by=user["email"],
                        review_reason="Another source's value was chosen on the finding's detail page.",
                    )
            conn.execute(
                "UPDATE contradiction_records SET status = 'resolved', resolved_at = now() WHERE id = %s AND org_id = %s",
                (detail["contradiction_id"], org_id),
            )
            conn.execute(
                "UPDATE portfolio_findings SET status = 'resolved', resolved_at = now(), reviewed_at = now(), reviewed_by = %s WHERE id = %s AND org_id = %s",
                (user["email"], finding_id, org_id),
            )
    except (StaleProposalError, InvalidProposalError, ValueError) as exc:
        message = quote(f"Nothing was changed: {exc}")
        return RedirectResponse(url=f"/orgs/{org_id}/today?error={message}", status_code=303)
    record_pilot_event(
        conn, org_id=org_id, user_id=str(user["id"]),
        event_name="attention_finding_reviewed",
        entity_type="portfolio_finding", entity_id=finding_id,
        metadata={"status": "resolved", "via": "chosen_value"},
    )
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/attention/findings/{finding_id}/reopen")
def reopen_attention_finding(
    org_id: str, finding_id: str, request: Request, user=Depends(require_org_access), conn=Depends(get_db),
):
    """Undo for Acknowledge / Resolved / Not important: the finding goes back on Today. Only for a
    finding this member may see."""
    if not can_act(request, conn, org_id, "finding", finding_id, user):
        return _unavailable(org_id)
    with conn.transaction():
        finding = conn.execute(
            "UPDATE portfolio_findings SET status = 'open', resolved_at = NULL, reviewed_at = clock_timestamp(), reviewed_by = %s "
            "WHERE id = %s AND org_id = %s AND status IN ('acknowledged', 'resolved', 'dismissed') RETURNING evidence_refs",
            (user["email"], finding_id, org_id),
        ).fetchone()
        if finding is None:
            raise HTTPException(status_code=404, detail="finding not found")
        ref = next((r for r in finding['evidence_refs'] or [] if r.get('contradiction_id')), None)
        if ref:
            from pmo_agents.portfolio_intelligence.claims import record_conflict_review
            record_conflict_review(conn, org_id=org_id, contradiction_id=ref['contradiction_id'], status='open',
                                   actor=user['email'], reason='Reopened for review from Today.')
        if any(r.get('follow_up_review_id') for r in finding['evidence_refs'] or []):
            raise HTTPException(status_code=400, detail='Use the follow-up completion or cancellation action.')
        impact_ref = next((r for r in finding['evidence_refs'] or [] if r.get('decision_impact_id')), None)
        if impact_ref:
            from pmo_agents.portfolio_intelligence.decision_diffusion import review_impact
            review_impact(conn, org_id, impact_ref['decision_impact_id'], 'open', user['email'], 'Reopened from Today.')
    record_pilot_event(
        conn, org_id=org_id, user_id=str(user["id"]), event_name="attention_finding_reviewed",
        entity_type="portfolio_finding", entity_id=finding_id, metadata={"status": "open", "undo": True},
    )
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/attention/findings/{finding_id}/status")
def update_attention_finding(
    org_id: str,
    finding_id: str,
    request: Request,
    status: str = Form(...),
    reason: str = Form(""),
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    if status not in {"acknowledged", "resolved", "dismissed"}:
        raise HTTPException(status_code=400, detail="invalid finding status")
    if not can_act(request, conn, org_id, "finding", finding_id, user):
        return _unavailable(org_id)
    with conn.transaction():
        finding = conn.execute("SELECT evidence_refs FROM portfolio_findings WHERE id = %s AND org_id = %s AND status = 'open' FOR UPDATE",
                               (finding_id, org_id)).fetchone()
        if finding is None:
            raise HTTPException(status_code=404, detail="finding not found or already reviewed")
        if any(r.get('follow_up_review_id') for r in finding['evidence_refs'] or []):
            raise HTTPException(status_code=400, detail='Use the personal review completion or cancellation action.')
        impact_ref = next((r for r in finding['evidence_refs'] or [] if r.get('decision_impact_id')), None)
        if impact_ref:
            from pmo_agents.portfolio_intelligence.decision_diffusion import review_impact
            try:
                review_impact(conn, org_id, impact_ref['decision_impact_id'], status, user['email'], reason)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        ref = next((r for r in finding['evidence_refs'] or [] if r.get('contradiction_id')), None)
        if ref:
            from pmo_agents.portfolio_intelligence.claims import record_conflict_review
            try:
                record_conflict_review(conn, org_id=org_id, contradiction_id=ref['contradiction_id'],
                                       status=status, actor=user['email'], reason=reason)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        result = conn.execute(
            """
            UPDATE portfolio_findings
            SET status = %s, reviewed_at = now(), reviewed_by = %s,
                resolved_at = CASE WHEN %s = 'resolved' THEN now() ELSE resolved_at END
            WHERE id = %s AND org_id = %s AND status = 'open'
            """,
            (status, user["email"], status, finding_id, org_id),
        )
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="finding not found or already reviewed")
    record_pilot_event(
        conn, org_id=org_id, user_id=str(user["id"]),
        event_name="attention_finding_reviewed",
        entity_type="portfolio_finding", entity_id=finding_id,
        metadata={"status": status},
    )
    return RedirectResponse(url=f"/orgs/{org_id}/today?removed={finding_id}", status_code=303)


@router.post("/orgs/{org_id}/attention/decisions/{decision_id}/outcome")
def record_decision_outcome_view(
    org_id: str,
    decision_id: str,
    request: Request,
    outcome_status: str = Form(...),
    summary: str = Form(...),
    user=Depends(require_org_access),
    conn=Depends(get_db),
):
    if not can_act(request, conn, org_id, "decision", decision_id, user):
        return _unavailable(org_id)
    row = conn.execute(
        "SELECT id FROM decision_records WHERE id = %s AND org_id = %s",
        (decision_id, org_id),
    ).fetchone()
    if row is None:
        return _unavailable(org_id)
    try:
        record_outcome(
            conn,
            decision_id,
            outcome_status=outcome_status,
            summary=summary,
            evidence=[{"source": "human_review", "reviewed_by": user["email"]}],
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(url=f"/orgs/{org_id}/today", status_code=303)


@router.post("/orgs/{org_id}/attention/finding/{finding_id}/jira-date-reply")
def record_jira_reply(org_id: str, finding_id: str, comparison: str = Form(...), outcome: str = Form(...),
                      reason: str = Form(...), request_id: str = Form(...),
                      user=Depends(require_org_access), conn=Depends(get_db)):
    member = str(user["id"])
    if not mcp_messages.website_sender_allowed(conn, org_id, member, finding_id, require_suggest=False):
        raise HTTPException(status_code=403, detail="Recording a reply requires Manager and Decide access.")
    try:
        jira_date_checks.record_reply(conn, org_id, member, finding_id, comparison, outcome, reason, request_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return RedirectResponse(f"/orgs/{org_id}/today/items/finding/{finding_id}?notice=Reply+recorded", status_code=303)


@router.post("/orgs/{org_id}/attention/finding/{finding_id}/send-message")
def send_finding_message(org_id: str, finding_id: str, connection_id: str = Form(...), jira_comparison: str = Form(""),
                         destination: str = Form(""), subject: str = Form(...), body: str = Form(...),
                         request_id: str = Form(...), user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        if not mcp_messages.website_sender_allowed(conn, org_id, str(user["id"]), finding_id):
            raise HTTPException(status_code=403, detail="Sending requires a project Manager assignment and an active Decide grant in the enabled pilot organization.")
        accounts = mcp_messages.choices(conn, org_id, str(user["id"]), finding_id)
        selected = next((row for row in accounts if row["id"] == connection_id), None)
        if not selected:
            raise PermissionError("Choose an available sending account.")
        draft = mcp_messages.prepare(conn, org_id, str(user["id"]), finding_id, connection_id,
                                     selected["transport"], destination, subject, body, request_id, jira_comparison)
        conn.commit()
        from pmo_agents.db import get_conn
        receipt = mcp_messages.send(get_conn, org_id, str(user["id"]), draft["draft_id"])
    except (PermissionError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    notice = (("Waiting for a reply from " + receipt["destination"] + ".") if jira_comparison and receipt["status"] == "accepted" else
              "The provider accepted your message." if receipt["status"] == "accepted" else
              "Delivery is unconfirmed. Check the recipient or channel before sending another message.")
    return RedirectResponse(f"/orgs/{org_id}/today/items/finding/{finding_id}?notice={quote(notice)}", status_code=303)


@router.post("/orgs/{org_id}/attention/finding/{finding_id}/calendar-invite")
def open_calendar_invite(org_id: str, finding_id: str, provider: str = Form(...), title: str = Form(...),
                         purpose: str = Form(""), invitees: str = Form(""), person: list[str] = Form([]),
                         user=Depends(require_org_access), conn=Depends(get_db)):
    """Sends the person on to a new, unsaved event in their own calendar. Only the two calendar hosts are possible."""
    try:
        everyone = ", ".join(filter(None, [*person, invitees]))
        result = calendar_invite.link(conn, org_id, str(user["id"]), finding_id, provider, title, purpose, everyone)
    except (PermissionError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return RedirectResponse(result["url"], status_code=303)


@router.post("/orgs/{org_id}/attention/finding/{finding_id}/schedule-meeting")
def schedule_finding_meeting(org_id: str, finding_id: str, connection_id: str = Form(...),
                             title: str = Form(...), agenda: str = Form(""), start_at: str = Form(...),
                             duration: int = Form(...), invitees: str = Form(...), request_id: str = Form(...),
                             user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        if not mcp_messages.website_sender_allowed(conn, org_id, str(user["id"]), finding_id, require_suggest=False):
            raise HTTPException(status_code=403, detail="Scheduling requires an assigned Manager with Decide in the enabled pilot.")
        start = datetime.fromisoformat(start_at)
        if start.tzinfo is None:
            start = start.replace(tzinfo=org_zone(conn,org_id))
        from pmo_agents.db import get_conn
        from pmo_agents import mcp_meetings
        result = mcp_meetings.schedule(get_conn, org_id, str(user["id"]), finding_id, connection_id, title,
                                      agenda, start.isoformat(), duration, invitees, request_id)
    except (PermissionError,ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result["status"] in ("scheduled","partial"):
        notice = "Meeting scheduled." + (" Some invitations need attention." if result["status"] == "partial" else "")
        if result["join_url"]:
            notice += " Join link: " + result["join_url"]
    else:
        notice = "Scheduling could not be confirmed. Check your host account before trying again."
    return RedirectResponse(f"/orgs/{org_id}/today/items/finding/{finding_id}?notice={quote(notice)}",status_code=303)


@router.get("/orgs/{org_id}/attention/finding/{finding_id}/smartsheet-access")
def finding_smartsheet_access(org_id: str, finding_id: str, user=Depends(require_org_access), conn=Depends(get_db)):
    try:
        return smartsheet_actions.check(conn,org_id,str(user["id"]),finding_id)
    except PermissionError as exc:
        raise HTTPException(status_code=404,detail="This finding is unavailable.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400,detail="Choose a valid finding.") from exc
