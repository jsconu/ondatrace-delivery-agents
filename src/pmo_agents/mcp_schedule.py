"""Human-initiated schedule actions within the authenticated assistant card."""
from datetime import date, datetime, time, timezone
from uuid import UUID

from pmo_agents import proposal_impact
from pmo_agents.portfolio_intelligence import shared_follow_ups as shared
from pmo_agents.portfolio_intelligence.attention_view import AttentionView
from pmo_agents.state_change_execution import accept_state_change_proposal, InvalidProposalError, StaleProposalError
from pmo_agents.state_change_proposals import create_state_change_proposal


def managed_project(conn, org, member, project_id, *, lock=False):
    sql = ("SELECT p.id, p.project_name, p.target_completion_date, u.email FROM projects p "
           "JOIN project_members pm ON pm.project_id=p.id AND pm.role='manager' "
           "JOIN user_orgs m ON m.org_id=p.org_id AND m.user_id=pm.user_id "
           "JOIN users u ON u.id=m.user_id WHERE p.org_id=%s AND p.id=%s AND m.user_id=%s")
    return conn.execute(sql + (" FOR UPDATE OF p FOR SHARE OF pm,m" if lock else ""),
                        (org, str(UUID(str(project_id))), member)).fetchone()


def forecast(conn, org, member, project_id, current_date, new_date, mode, request_id):
    if mode not in ("preview", "save"):
        raise ValueError("Choose preview or save.")
    if mode == "save":
        UUID(request_id)
    new = date.fromisoformat(new_date)
    if new.isoformat() != new_date:
        raise ValueError("Choose a date in YYYY-MM-DD format.")
    with conn.transaction():
        project = managed_project(conn, org, member, project_id, lock=mode == "save")
        if not project:
            raise PermissionError("Only an assigned manager of this project can edit its forecast.")
        current = project["target_completion_date"]
        if (current or "") != current_date:
            raise ValueError("The forecast changed. Refresh the project before editing.")
        if new_date == current:
            raise ValueError("Choose a different forecast date.")
        receipt = dict(organization_id=org, viewer_user_id=member, project_id=project_id,
                       current_date=current_date, new_date=new_date, mode=mode)
        if mode == "preview":
            return {**receipt, "impact": proposal_impact.preview_dates(conn, org, member, project_id, current, new)}
        reason = "Project manager edited the Ondatrace forecast in Claude."
        proposal = create_state_change_proposal(conn, org_id=org, project_id=project_id, target_type="project",
                    target_id=project_id, field_name="target_completion_date", proposed_value=new_date,
                    current_value=current, rationale=reason, proposed_by=project["email"])
        try:
            result = accept_state_change_proposal(conn, org, proposal, reviewed_by=project["email"],
                        review_reason=reason, accepted_by_user_id=member)
        except (StaleProposalError, InvalidProposalError) as exc:
            raise ValueError(str(exc)) from exc
        if not result["applied"]:
            raise ValueError("The project forecast could not be updated.")
        return {**receipt, "proposal_id": str(proposal), "changed_by": project["email"]}


def schedule_finding(item):
    return bool(item and not item.get("shared_follow_up") and not item.get("personal_follow_up")
                and (item.get("kind") == "outcome_follow_up" or item.get("schedule_conflict")))


def _iso(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _long(day):
    return f"{day:%B} {day.day}, {day.year}"


def suggest_dates(conn, org, detail, forecasts):
    """Add a suggested new target date, with its reason, to each forecast that has an honest basis for one:
    a proposed change already waiting on Today, or work this project waits on that moved later (the target
    moves by the same number of days). No basis, no suggestion."""
    impact = detail.get("diffusion") or {}
    moved_from, moved_to = _iso(impact.get("observed_value")), _iso(impact.get("expected_value"))
    for forecast in forecasts:
        current = _iso(forecast["target_completion_date"])
        waiting = conn.execute(
            "SELECT proposed_value FROM state_change_proposals WHERE org_id=%s AND project_id=%s AND target_type='project' "
            "AND field_name='target_completion_date' AND status='open' ORDER BY created_at DESC LIMIT 1",
            (org, forecast["project_id"])).fetchone()
        proposed = _iso(waiting["proposed_value"]) if waiting else None
        if proposed and proposed != current:
            forecast["suggested_date"] = proposed.isoformat()
            forecast["suggested_reason"] = "A proposed change to this date is already waiting on Today."
        elif (current and moved_from and moved_to and moved_to > moved_from
              and str(impact.get("target_project_id")) == forecast["project_id"]):
            days = (moved_to - moved_from).days
            forecast["suggested_date"] = (current + (moved_to - moved_from)).isoformat()
            forecast["suggested_reason"] = (
                f"The work this project waits on moved {days} {'day' if days == 1 else 'days'} later, from "
                f"{_long(moved_from)} to {_long(moved_to)}. This moves the target date by the same amount.")
    return forecasts


def align_with(conn, org, member, item_id, detail, limit=5):
    """People worth checking with before a date changes, each with the reason: whoever approved the change the
    finding follows, managers of the other projects on it, and people who wrote its evidence. Only names the
    viewer can already see on this finding; managers are limited to members who can read it."""
    people, seen = [], set()

    def add(name, why):
        key = " ".join(str(name or "").split()).casefold()
        if key and key not in seen and len(people) < limit:
            seen.add(key)
            people.append({"name": " ".join(str(name).split()), "why": why})

    decision_id = (detail.get("diffusion") or {}).get("decision_id")
    if decision_id:
        decided = conn.execute("SELECT actor FROM decision_records WHERE org_id=%s AND id=%s", (org, decision_id)).fetchone()
        if decided and decided["actor"]:
            add(decided["actor"], "Approved the change this finding follows")
    readers = {str(p["id"]) for p in shared.recipients(conn, org, member, "finding", item_id)}
    for project in detail.get("projects") or []:
        for manager in conn.execute(
                "SELECT u.id, u.email FROM project_members pm JOIN users u ON u.id=pm.user_id "
                "WHERE pm.project_id=%s AND pm.role='manager' ORDER BY u.email", (project["id"],)).fetchall():
            if str(manager["id"]) != member and str(manager["id"]) in readers:
                add(manager["email"], "Manages " + project["name"])
    for source in detail.get("evidence") or []:
        if source.get("author") and not source.get("is_meeting") and not source.get("restricted"):
            add(source["author"], "In the evidence: " + (source.get("source_label") or "a source"))
    return people


def recommended_action(detail, options):
    """The one action the card should show first, or None. A date Ondatrace can suggest comes first (for the
    project the finding is about, when it is one of them); otherwise, when a date still needs confirming and
    nobody has been asked, asking comes first. Anything else is left in its usual order."""
    suggested = [f for f in options.get("owned_forecasts") or [] if f.get("suggested_date")]
    if suggested:
        about = str((detail.get("diffusion") or {}).get("target_project_id"))
        first = next((f for f in suggested if f["project_id"] == about), suggested[0])
        names = [person["name"] for person in options.get("align_with") or []][:3]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else ""
        return {"kind": "forecast", "project_id": first["project_id"],
                "why": "Ondatrace has a date to suggest for " + first["name"] + ". The date is yours to change" +
                       (". Others depend on it, so reach out to " + listed + " first." if listed else ".")}
    check = options.get("date_check")
    if check is not None and not check.get("state"):
        return {"kind": "ask_date", "why": "The date needs confirming before anything changes."}
    return None


def finding_options(conn, org, member, item_id, detail):
    options = _finding_options(conn, org, member, item_id, detail)
    first = None if options.get("jira_date_check") else recommended_action(detail, options)
    return {**options, "recommended_action": first} if first else options


def _finding_options(conn, org, member, item_id, detail):
    from pmo_agents.jira_date_checks import comparison
    jira = comparison(conn, org, detail)
    if jira:
        project = detail["diffusion"]["target_project_id"]
        return {"owned_forecasts": [], "jira_date_check": jira,
                "can_record_jira_reply": bool(managed_project(conn, org, member, project))}
    impact = detail.get("diffusion") or {}
    if any(ref.get("source") in ("jira", "jira_cloud_ppm") and
           impact.get("artifact_key") == "source:" + str(ref.get("task_source_id"))
           for ref in impact.get("evidence_refs", [])):
        ticket_date = conn.execute("SELECT 1 FROM decision_records WHERE org_id=%s AND id=%s "
                                   "AND applied_change->>'field'='due_date'", (org, impact["decision_id"])).fetchone()
        if ticket_date:
            return {"owned_forecasts": []}
    forecasts = []
    for project in detail["projects"]:
        owned = managed_project(conn, org, member, project["id"])
        if owned:
            forecasts.append({"project_id": str(owned["id"]), "name": owned["project_name"],
                              "target_completion_date": owned["target_completion_date"]})
    guidance = {"owned_forecasts": suggest_dates(conn, org, detail, forecasts)}
    if forecasts:
        guidance["align_with"] = align_with(conn, org, member, item_id, detail)
    if not schedule_finding(detail):
        return guidance
    active = next((r for r in shared.for_item(conn, org, member, "finding", item_id)
                   if r["coordination_state"] in shared.OPEN), None)
    if active:
        return {**guidance, "date_check": {"state": active["coordination_state"], "owner": active["owner_label"]}}
    people = shared.recipients(conn, org, member, "finding", item_id)
    return {**guidance, "date_check": {"recipients": [{"id": str(p["id"]), "label": p["email"]} for p in people
                                       if str(p["id"]) != member]}}


def request_check(conn, org, member, finding_id, recipient_id, review_on, question, request_id):
    item = AttentionView.for_member(conn, org, member).item("finding", str(UUID(finding_id)))
    if not schedule_finding(item) or recipient_id == member:
        raise ValueError("Choose another member for a visible schedule follow-up.")
    due = datetime.combine(date.fromisoformat(review_on), time.max, tzinfo=timezone.utc)
    review = shared.create(conn, org, member, "finding", finding_id, recipient_id, due, question, request_id)
    return dict(organization_id=org, viewer_user_id=member, finding_id=finding_id, recipient_id=recipient_id,
                review_id=review, request_id=request_id)
