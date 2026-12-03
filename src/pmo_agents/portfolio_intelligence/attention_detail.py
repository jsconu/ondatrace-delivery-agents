"""Everything behind one Today attention item, for its detail page.

The Attention Queue (attention.py) is deliberately short: a headline and one line of why. This
module answers "why should I believe this?" for a single item: its source messages (as traced by
evidence_chain.py, the same links the visibility rule checks), the open risk or issue and the
project relationship behind a cross-project finding, or a decision's expected outcome -- and how
those pieces were connected.

Called only through attention_view.AttentionView, which has already decided the viewer may see the
item. Nothing here runs a model or changes state. Every query is scoped by org_id, so an item id
from another organization reads exactly like one that doesn't exist.
"""

from __future__ import annotations

import json
import re
from pmo_agents import source_marks
from pmo_agents.provenance import source_url as _source_url

from pmo_agents.portfolio_intelligence.attention import contradiction_headline, _customer_facing_findings
from pmo_agents.portfolio_intelligence.contradictions import describe_contradictions
from pmo_agents.portfolio_intelligence.evidence_chain import SourceLink
from pmo_agents.portfolio_intelligence.claims import claim_context
from pmo_agents.source_access import ACCEPTED_FROM_OWN_SOURCES, can_see
from pmo_agents.state_change_proposals import describe_proposal, format_value

_SOURCE_LABELS = {
    "outlook_email": "Email (Outlook)",
    "gmail": "Email (Gmail)",
    "email": "Email",
    "meeting_transcript": "Meeting transcript",
    "slack": "Slack",
    "jira": "Jira",
    "calendar": "Calendar",
    "manual": "Added by hand",
    "prior_launch_review": "Prior launch review",
    "human_review": "Recorded by a reviewer",
    "industry_research": "Industry research · inferred summary",
    "schedule": "Schedule",
}


def source_label(source: str | None) -> str:
    if not source:
        return "Unknown source"
    return _SOURCE_LABELS.get(source, source.replace("_", " ").capitalize())


def _task_text(ref: dict) -> str | None:
    """A schedule task cited as evidence (risk rules cite the overdue task and the work waiting on it)."""
    if not ref.get("task_id") or not ref.get("title"):
        return None
    details = [str(ref["status"]).replace("_", " ")] if ref.get("status") else []
    if ref.get("due_date"):
        details.append(f"due {ref['due_date']}")
    if ref.get("role") == "root_overdue":
        details.append("overdue")
    elif ref.get("role") == "downstream_dependent":
        details.append("waiting on it")
    return f"Task '{ref['title']}'" + (f" ({', '.join(details)})" if details else "")


def _is_meeting(source: str | None) -> bool:
    return bool(source) and ("meeting" in source or "transcript" in source)


def _field_label(field: str | None) -> str:
    return (field or "").split(".", 1)[-1].replace("_", " ")


def _messages(conn, org_id: str, ids: list[str]) -> dict[str, dict]:
    if not ids:
        return {}
    rows = conn.execute(
        "SELECT id, source, author, body, occurred_at, source_reliability, actor_role, source_url "
        "FROM inbox_messages WHERE org_id = %s AND id = ANY(%s::uuid[])",
        (org_id, ids),
    ).fetchall()
    return {str(r["id"]): dict(r) for r in rows}


def _evidence(conn, org_id: str, links: list[SourceLink], viewer_user_id: str) -> list[dict]:
    """One evidence entry per source link. A link naming a stored message becomes that message
    (author, time, text, reliability); a link that only names its source is shown as such.

    A link whose source the viewer can't read keeps only its source and time (`restricted`): a leader
    seeing a project manager's shared takeaway (leader_sharing) never gets the message, the meeting
    quote or the sender. Each link is checked on its own, under the same rule as the item
    (source_access.audiences), for messages, meetings and task sources alike."""
    message_ids = [l.message_id for l in links if l.message_id]
    messages = _messages(conn, org_id, message_ids)
    from pmo_agents.source_access import audiences
    link_readers = audiences(conn, org_id, {i: [l.ref] for i, l in enumerate(links)})
    accepters = [str(l.ref["accepted_by"]) for l in links if l.ref.get("kind") == ACCEPTED_FROM_OWN_SOURCES]
    emails = {str(r["id"]): r["email"] for r in conn.execute(
        "SELECT id, email FROM users WHERE id = ANY(%s::uuid[])", (accepters,)).fetchall()} if accepters else {}
    evidence = []
    for index, link in enumerate(links):
        ref, context = link.ref, link.context
        if ref.get("kind") == ACCEPTED_FROM_OWN_SOURCES:
            # A project fact a person accepted from their own sources: who, never what the sources say.
            who = emails.get(str(ref["accepted_by"]), "a former member")
            evidence.append({
                "source": None, "source_label": "Their own sources", "is_meeting": False, "meeting_title": None,
                "author": who, "actor_role": None, "occurred_at": None, "text": None, "reliability": None,
                "context": context, "restricted": True, "accepted_from_own_sources": True,
            })
            continue
        message = messages.get(link.message_id) if link.message_id else None
        if link.message_id and message is None:
            continue
        source = (message or {}).get("source") or ref.get("source") or ("schedule" if _task_text(ref) else None)
        meeting_title = ref.get("meeting_title")
        restricted = not can_see(link_readers.get(index, frozenset()), viewer_user_id)
        if restricted:
            tool = source_marks.tool_for(source, None)
            evidence.append({
                "source": source,
                "source_label": source_marks.label(tool) if tool else source_label(source),
                "tool": tool,
                "is_meeting": _is_meeting(source) or bool(meeting_title),
                "meeting_title": None,
                "author": None,
                "actor_role": None,
                "occurred_at": (message or {}).get("occurred_at") or ref.get("occurred_at"),
                "text": None,
                "reliability": (message or {}).get("source_reliability"),
                "context": context,
                "restricted": True,
            })
            continue
        author = (message or {}).get("author") or ref.get("author")
        text = (message or {}).get("body") or ref.get("excerpt") or ref.get("summary") or _task_text(ref)
        tool = source_marks.tool_for(source, author)
        saved_by = source_marks.saved_by(author)
        if saved_by and text:
            # A tool Ondatrace doesn't group (monday.com, ...) is kept by name at the front of the note;
            # the mark and label already say it, so don't repeat it in the text.
            text = re.sub(r"^\([^)]{1,30}\) ", "", text)
        evidence.append({
            "source": source,
            "source_label": source_marks.label(tool) if tool else source_label(source),
            "tool": tool,
            "is_meeting": _is_meeting(source) or bool(meeting_title),
            "meeting_title": meeting_title,
            "author": saved_by or author,
            "actor_role": (message or {}).get("actor_role"),
            "occurred_at": (message or {}).get("occurred_at"),
            "text": text,
            "restricted": False,
            "url": _source_url((message or {}).get("source_url") or ref.get("url")),
            "excerpt": ref.get("excerpt"),
            "reliability": (message or {}).get("source_reliability"),
            "context": context,
        })
    return evidence


def _projects(conn, org_id: str, ids: list[str]) -> list[dict]:
    if not ids:
        return []
    rows = conn.execute(
        "SELECT id, project_name FROM projects WHERE org_id = %s AND id = ANY(%s::uuid[])",
        (org_id, ids),
    ).fetchall()
    names = {str(r["id"]): r["project_name"] for r in rows}
    return [{"id": pid, "name": names[pid]} for pid in ids if pid in names]


def _finding_detail(conn, org_id: str, finding_id: str, evidence: list[dict]) -> dict | None:
    row = conn.execute(
        "SELECT * FROM portfolio_findings WHERE id = %s AND org_id = %s",
        (finding_id, org_id),
    ).fetchone()
    if row is None:
        return None
    row = dict(row)
    project_ids = [str(x) for x in (row["affected_project_ids"] or [])]
    detail = {
        "type": "finding",
        "id": str(row["id"]),
        "kind": row["finding_type"],
        "status": row["status"],
        "severity": row["severity"],
        "headline": row["headline"],
        "why": row["explanation"],
        "action": row["suggested_action"],
        "decision_needed": row["decision_needed"],
        "decision_deadline": row['decision_deadline'],
        "confidence": row["confidence"],
        "currently_supported": row.get("currently_supported") is not False,
        "first_observed_at": row["first_observed_at"],
        "last_observed_at": row["last_observed_at"],
        "reviewed_at": row.get("reviewed_at"),
        "reviewed_by": row.get("reviewed_by"),
        "today_review_on": row.get("today_review_on"),
        "projects": _projects(conn, org_id, project_ids),
        "evidence": evidence,
        "reasoning": [],
        "facts": [],
        # Detail ranking must explain the same structured customer exposure that ranked the
        # queue candidate. Re-evaluate it from current org-scoped metadata rather than trusting
        # a presentation-only flag from the list view.
        "customer_facing": str(row["id"]) in _customer_facing_findings(conn, org_id, [row]),
    }
    detail["review_history"] = [dict(r) for r in conn.execute(
        "SELECT status, reviewed_at, reviewed_by FROM attention_finding_reviews WHERE org_id = %s AND finding_id = %s ORDER BY id DESC LIMIT 20",
        (org_id, finding_id),
    ).fetchall()]
    if row.get('currently_supported') is False:
        detail['why'] = 'Needs recheck: the latest scan no longer supports this impact. Previously: ' + detail['why']
        detail['action'] = 'Review whether this impact still applies.'
    review_ref = next((r for r in row['evidence_refs'] if r.get('follow_up_review_id')), None)
    if review_ref:
        review = conn.execute('SELECT id, entity_type, entity_id, review_at, status, coordination_state FROM follow_up_reviews WHERE org_id = %s AND id = %s',
                              (org_id, review_ref['follow_up_review_id'])).fetchone()
        if review:
            detail['shared_follow_up' if review['coordination_state'] else 'personal_follow_up'] = dict(review)
    impact_ref = next((r for r in row['evidence_refs'] if r.get('decision_impact_id')), None)
    if impact_ref:
        impact = conn.execute('SELECT * FROM decision_impacts WHERE id = %s AND org_id = %s',
                              (impact_ref['decision_impact_id'], org_id)).fetchone()
        if impact:
            detail['diffusion'] = dict(impact)
            detail['reasoning'] += [(impact['explanation'], 'inference'),
                ('A matching source value is one observation. No downstream changes or messages are sent automatically.', 'policy')]
    if row["finding_type"] == "contradiction":
        detail["headline"] = contradiction_headline(conn, org_id, row) or detail["headline"]
        _add_contradiction(conn, org_id, row, detail)
    elif row["finding_type"] == "cross_project_impact":
        _add_cross_project(conn, org_id, row, detail)
    return detail


def _add_contradiction(conn, org_id: str, finding: dict, detail: dict) -> None:
    ref = next((r for r in (finding["evidence_refs"] or []) if r.get("contradiction_id")), None)
    if not ref:
        return
    contradiction = conn.execute(
        "SELECT * FROM contradiction_records WHERE id = %s AND org_id = %s",
        (ref["contradiction_id"], org_id),
    ).fetchone()
    if contradiction is None:
        return
    field = _field_label(contradiction["subject_type"])
    detail["schedule_conflict"] = field in {"due date", "target completion date", "planned start date"}
    # The same plain-language explanation Today's card shows, rather than the text stored when the
    # finding was promoted (older findings stored only "X vs Y").
    detail["why"] = describe_contradictions(conn, [dict(contradiction)])[str(contradiction["id"])]["explanation"]
    claims = list(contradiction.get("claim_set") or []) or [
        contradiction["claim_a"] or {}, contradiction["claim_b"] or {}
    ]
    confidences = []
    # The competing values, each with the proposal behind it, so the page can offer "Use this value".
    detail["contradiction_id"] = str(contradiction["id"])
    detail["contradiction_status"] = contradiction["status"]
    detail["calibration_key"] = f"contradiction:{contradiction.get('conflict_type') or 'value'}"
    detail["claims"] = []
    detail['can_choose_value'] = (contradiction.get('conflict_type', 'value') == 'value'
                                  and all(c.get('proposal_id') for c in claims))
    detail['semantic_conflict'] = contradiction.get('conflict_type', 'value') != 'value'
    for claim in claims:
        value = claim.get("value")
        proposal_id = claim.get("proposal_id")
        proposal = None
        if proposal_id:
            proposal = conn.execute(
                "SELECT confidence, status, rationale, target_type FROM state_change_proposals "
                "WHERE id = %s AND org_id = %s",
                (proposal_id, org_id),
            ).fetchone()
        if proposal and proposal["confidence"] is not None:
            confidences.append((value, proposal["confidence"]))
        # The evidence entries for this side were traced by evidence_chain with this context.
        context = claim_context(claim) if claim.get("predicate") else f"Says the {field} is {value}"
        sources = sorted({e["source_label"] for e in detail["evidence"] if e["context"] == context})
        detail["claims"].append({
            "value": format_value(value),
            "proposal_id": str(proposal_id) if proposal else None,
            "status": proposal["status"] if proposal else None,
            "rationale": proposal["rationale"] if proposal else None,
            "target_type": proposal["target_type"] if proposal else None,
            "sources": sources,
            "predicate": (claim.get('predicate') or field).replace('_', ' '),
            "scope": claim.get('comparison_scope'),
            "authority": claim.get('authority_metadata', {}).get('sources', []),
        })
    if detail['semantic_conflict']:
        detail['reasoning'] += [(contradiction['explanation'], 'inference'),
            ('These statements may both be accurate. Resolving the gap does not authorize a new date, commitment or allocation.', 'policy')]
        return
    values = [str(c.get("value")) for c in claims]
    distinct_values = list(dict.fromkeys(values))
    if len(claims) == 2:
        evidence_summary = f"Two sources give different values for the {field}: {values[0]} and {values[1]}."
    else:
        evidence_summary = (
            f"{len(claims)} sources give {len(distinct_values)} conflicting values for the {field}: "
            + ", ".join(distinct_values) + "."
        )
    detail["reasoning"].append((evidence_summary, "evidence"))
    if len(confidences) == len(claims):
        detail["reasoning"].append((
            "How sure the reading of each source was: "
            + " and ".join(f"{round(float(confidence) * 100)}% for {value}" for value, confidence in confidences) + ".",
            "evidence",
        ))
    detail["reasoning"].append((
        (
            "Neither value is picked automatically, and the newest isn't assumed to be right. "
            "Resolving this review does not write either value into the project or source system."
            if not detail['can_choose_value']
            else
            "Neither value is picked automatically, and the newest isn't assumed to be right. "
            "The project keeps its current value until someone confirms which one is correct."
        ),
        "policy",
    ))


def _add_cross_project(conn, org_id: str, finding: dict, detail: dict) -> None:
    refs = finding["evidence_refs"] or []
    item_ref = next((r for r in refs if r.get("kind") in ("risk", "issue")), None)
    date_ref = next((r for r in refs if r.get("kind") == "date_conflict"), None)
    rel_ref = next((r for r in refs if r.get("kind") == "project_relationship"), None)
    source_item = None
    if item_ref:
        if item_ref["kind"] == "risk":
            source_item = conn.execute(
                "SELECT r.risk_description AS description, r.severity, r.suggested_action, p.project_name "
                "FROM risk_register r JOIN projects p ON p.id = r.project_id "
                "WHERE r.project_id = %s AND r.risk_key = %s AND p.org_id = %s",
                (item_ref["project_id"], item_ref["key"], org_id),
            ).fetchone()
        else:
            source_item = conn.execute(
                "SELECT i.issue_description AS description, i.severity, i.suggested_action, p.project_name "
                "FROM issue_log i JOIN projects p ON p.id = i.project_id "
                "WHERE i.project_id = %s AND i.issue_key = %s AND p.org_id = %s",
                (item_ref["project_id"], item_ref["key"], org_id),
            ).fetchone()
    relationship = None
    if rel_ref:
        relationship = conn.execute(
            "SELECT r.relationship_type, r.description, r.confidence, s.project_name AS source_name, "
            "t.project_name AS target_name "
            "FROM project_relationships r "
            "JOIN projects s ON s.id = r.source_project_id "
            "JOIN projects t ON t.id = r.target_project_id "
            "WHERE r.id = %s AND r.org_id = %s",
            (rel_ref["relationship_id"], org_id),
        ).fetchone()
    if source_item:
        kind = item_ref["kind"]
        detail["facts"].append({
            "label": f"Open {kind} in {source_item['project_name']}",
            "text": source_item["description"],
            "severity": source_item["severity"],
            "note": source_item["suggested_action"],
        })
        detail["reasoning"].append((
            f"{source_item['project_name']} has an open {source_item['severity']} {kind}: "
            f"{source_item['description']}",
            "evidence",
        ))
    if relationship:
        link = relationship["relationship_type"].replace("_", " ")
        detail["facts"].append({
            "label": f"How {relationship['source_name']} and {relationship['target_name']} are linked",
            "text": relationship["description"] or f"Recorded as a {link}.",
            "severity": None,
            "note": f"Relationship type: {link}",
        })
        detail["reasoning"].append((
            f"{relationship['source_name']} and {relationship['target_name']} are linked by a {link}"
            + (f": {relationship['description']}" if relationship["description"] else "."),
            "evidence",
        ))
        if date_ref:
            _add_date_conflict(conn, org_id, rel_ref["relationship_id"], relationship, detail)
        else:
            detail["reasoning"].append((
                f"So a problem in {relationship['source_name']} can carry over to "
                f"{relationship['target_name']}, even if {relationship['target_name']}'s own data looks fine.",
                "inference",
            ))


def _add_date_conflict(conn, org_id: str, relationship_id: str, relationship: dict, detail: dict) -> None:
    """Today's dates on both sides of the link (cross_project._date_conflicts), read live rather than from the saved
    explanation, so the detail never shows a date that has since moved."""
    dates = conn.execute(
        "SELECT s.target_completion_date AS upstream, t.target_completion_date AS downstream, t.id AS downstream_id "
        "FROM project_relationships r JOIN projects s ON s.id = r.source_project_id JOIN projects t ON t.id = r.target_project_id "
        "WHERE r.id = %s AND r.org_id = %s", (relationship_id, org_id)).fetchone()
    if dates is None:
        return
    upstream, downstream = relationship["source_name"], relationship["target_name"]
    detail["facts"].append({
        "label": f"Target dates of {upstream} and {downstream}",
        "text": f"{upstream}: {dates['upstream'] or 'not set'}. {downstream}: {dates['downstream'] or 'not set'}.",
        "severity": None,
        "note": "Read from the projects now; a date set in a connected tool may be newer.",
    })
    if dates["upstream"]:
        early = conn.execute(
            "SELECT name, target_date FROM project_milestones WHERE project_id = %s AND target_date IS NOT NULL "
            "AND target_date < %s AND lower(coalesce(status, '')) <> ALL(%s) ORDER BY target_date, name LIMIT 5",
            (dates["downstream_id"], dates["upstream"], ["done", "complete", "completed", "closed", "cancelled", "canceled"]),
        ).fetchall()
        if early:
            detail["facts"].append({
                "label": f"Open {downstream} milestones due before {upstream}",
                "text": ", ".join(f"{m['name']} ({m['target_date']})" for m in early),
                "severity": None,
                "note": None,
            })
    reason = (f"Because {downstream} waits on {upstream}, dates in {downstream} that fall before {upstream} finishes "
              "may not be achievable. The link doesn't say which dates truly depend on each other, so this is a prompt "
              "to check with both owners, not a forecast.")
    detail["reasoning"].append((reason, "inference"))


def _proposal_detail(conn, org_id: str, proposal_id: str, evidence: list[dict]) -> dict | None:
    row = conn.execute(
        "SELECT scp.*, p.project_name, t.title AS target_title, t.due_date AS task_due_date "
        "FROM state_change_proposals scp "
        "LEFT JOIN projects p ON p.id = scp.project_id "
        "LEFT JOIN tasks t ON t.id = scp.target_id AND scp.target_type = 'task' "
        "WHERE scp.id = %s AND scp.org_id = %s",
        (proposal_id, org_id),
    ).fetchone()
    if row is None:
        return None
    row = dict(row)
    described = describe_proposal(row)
    field = _field_label(row["field_name"])
    detail = {
        "type": "proposal",
        "id": str(row["id"]),
        "kind": "possible_connection" if row["target_type"] == "execution_relationship" else "proposed_change",
        "status": row["status"],
        "severity": "medium",
        "headline": described["headline"],
        "why": row["rationale"],
        "action": None,
        "decision_needed": False,
        "confidence": row["confidence"],
        "first_observed_at": row["created_at"],
        "last_observed_at": None,
        "projects": ([{"id": str(row["project_id"]), "name": row["project_name"]}] if row["project_id"] else []),
        "evidence": evidence,
        "reasoning": [],
        "facts": [],
        "proposal": row,
        "reviewed_at": row["reviewed_at"],
        "reviewed_by": row["reviewed_by"],
        "today_review_on": row.get("today_review_on"),
        "assumptions": [a for a in (row["assumptions"] or []) if a],
        "change": None,
    }
    if row["status"] == "accepted":
        detail["external_updates"] = [dict(r) for r in conn.execute(
            "SELECT tool, record_id, status FROM outbound_changes WHERE org_id = %s AND proposal_id = %s ORDER BY created_at, id",
            (org_id, proposal_id),
        ).fetchall()]
    if row['target_type'] == 'industry_impact':
        impact = conn.execute('SELECT * FROM industry_project_impacts WHERE org_id = %s AND id = %s', (org_id, row['target_id'])).fetchone()
        if impact:
            detail.update(verification_status=impact['status'], first_observed_at=impact['first_observed_at'],
                          last_observed_at=impact['last_observed_at'], currently_observed=impact['currently_observed'])
            detail['reasoning'].append(('Confirmation records project relevance, not verification of every claim in the article. Downstream impacts still need review.', 'policy'))
    if row['target_type'] == 'execution_relationship':
        graph = conn.execute(
            "SELECT * FROM execution_graph_relationships WHERE id = %s AND org_id = %s",
            (row['target_id'], org_id),
        ).fetchone()
        if graph:
            detail['projects'] = _projects(conn, org_id, [str(graph['source_project_id']), str(graph['target_project_id'])])
            detail['first_observed_at'] = graph['first_observed_at']
            detail['last_observed_at'] = graph['last_observed_at']
            detail['verification_status'] = graph['status']
            detail['currently_observed'] = graph['currently_observed']
            detail['calibration_key'] = f"possible_connection:{graph['relationship_type']}"
            detail['reasoning'].append((
                'Only human confirmation creates a link used for cross-project impact. Confidence is a heuristic, not authority.',
                'policy',
            ))
    if row["field_name"] != "create":
        detail["change"] = {
            "field": field,
            "current": row["current_value"],
            "proposed": row["proposed_value"],
        }
    if detail["evidence"]:
        detail["reasoning"].append((
            f"{len(detail['evidence'])} source{'s support' if len(detail['evidence']) != 1 else ' supports'} this change.",
            "evidence",
        ))
    impact = row["impact_time"] or {}
    if impact.get("days"):
        detail["reasoning"].append((
            f"Estimated schedule impact: {impact['days']} day{'s' if impact['days'] != 1 else ''}"
            + (", on the critical path." if impact.get("critical") else "."),
            "inference",
        ))
    detail["reasoning"].append((
        "Nothing changes until someone accepts it. Accepting applies it through the app's checked "
        "update path; deferring or rejecting records the decision.",
        "policy",
    ))
    contradiction = conn.execute(
        "SELECT f.id FROM contradiction_records c "
        "JOIN portfolio_findings f ON f.org_id = c.org_id AND f.finding_type = 'contradiction' "
        "  AND f.status = 'open' AND f.evidence_refs @> jsonb_build_array(jsonb_build_object('contradiction_id', c.id::text)) "
        "WHERE c.org_id = %s AND c.status = 'open' AND c.evidence_refs @> %s::jsonb LIMIT 1",
        (org_id, json.dumps([{"proposal_id": str(row["id"])}])),
    ).fetchone()
    detail["related_finding_id"] = str(contradiction["id"]) if contradiction else None
    return detail


def _decision_detail(conn, org_id: str, decision_id: str, evidence: list[dict]) -> dict | None:
    row = conn.execute(
        "SELECT d.*, p.project_name FROM decision_records d "
        "LEFT JOIN projects p ON p.id = d.project_id "
        "WHERE d.id = %s AND d.org_id = %s",
        (decision_id, org_id),
    ).fetchone()
    if row is None:
        return None
    row = dict(row)
    tracking = row["outcome_status"] in ("pending", "mixed", "failed")
    applied = row['applied_change'] if row['applied_change'].get('target_type') == 'task' else None
    recorded = row['status'] != 'proposed' and not tracking
    expected = row["expected_outcome"] or {}
    detail = {
        "type": "decision",
        "id": str(row["id"]),
        "kind": "decision_outcome" if tracking else "recorded_decision" if recorded else "decision_needed",
        "status": row["status"],
        "severity": "high" if row["outcome_status"] == "failed" else "medium",
        "headline": (
            f"Check outcome: {row['decision_text']}" if tracking else row['decision_text'] if recorded else f"Decision needed: {row['decision_text']}"
        ),
        "why": row.get("outcome_summary") or row.get("rationale") or ("Recorded decision." if recorded else "Management decision requires attention."),
        "action": "Review the evidence and outcome." if tracking else "Review the recorded decision and its follow-through." if recorded else "Review and decide.",
        "decision_needed": not tracking and not recorded,
        "confidence": None,
        "first_observed_at": row["decided_at"] or row["created_at"],
        "last_observed_at": row["outcome_checked_at"],
        "today_review_on": row.get("today_review_on"),
        "projects": ([{"id": str(row["project_id"]), "name": row["project_name"]}] if row["project_id"] else []),
        "evidence": evidence,
        "reasoning": [],
        "facts": [],
        "decision": row,
        "applied_change": applied,
    }
    who = row["actor"] or "someone"
    detail["reasoning"].append((f"Decided by {who}: {row['decision_text']}.", "evidence"))
    if row["rationale"]:
        detail["reasoning"].append((f"Why it was made: {row['rationale']}", "evidence"))
    if expected.get("goal"):
        detail["reasoning"].append((
            f"What it was meant to achieve: {expected['goal']}"
            + (f" (success looks like: {expected['success_signal']})." if expected.get("success_signal") else "."),
            "evidence",
        ))
    if tracking:
        detail["reasoning"].append((
            "A recommendation isn't counted as a success. This stays open until someone records "
            "whether the decision actually worked.",
            "policy",
        ))
    return detail


def build_detail(
    conn, org_id: str, item_type: str, item_id: str, links: list[SourceLink], viewer_user_id: str,
) -> dict | None:
    """The full detail for one attention item, or None when it doesn't exist in this org. `links` are
    the item's source links from evidence_chain.source_links."""
    builders = {"finding": _finding_detail, "proposal": _proposal_detail, "decision": _decision_detail}
    if item_type not in builders:
        return None
    return builders[item_type](conn, org_id, item_id, _evidence(conn, org_id, links, viewer_user_id))
