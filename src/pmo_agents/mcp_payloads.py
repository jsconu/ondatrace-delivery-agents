"""JSON schemas for decoded MCP content, separate from the SDK's {result: string} transport wrapper.

Required fields and meaningful nested records are pinned; extra fields remain allowed for additive releases.
These describe the client contract, never substitute for server authorization.
"""
from __future__ import annotations

S = {"type": "string"}
B = {"type": "boolean"}
N = {"type": "integer", "minimum": 0}
O = {"type": "object"}
NS = {"type": ["string", "null"]}
NO = {"type": ["object", "null"]}
NI = {"type": ["integer", "null"]}


def array(items=O):
    return {"type": "array", "items": items}


def record(required: dict, optional: dict | None = None):
    return {"type": "object", "required": list(required), "properties": {**required, **(optional or {})}}


IDENTITY = {"organization_id": S, "viewer_user_id": S}
HANDLE = {"item_type": {"enum": ["finding", "proposal", "decision"]}, "item_id": S}
SOURCE = record({"source": S}, {"project": S, "state": S, "last_successful_check": NS, "reason": S,
                                "most_recent_attempt": NS, "evidence_may_be_incomplete": B})
HEALTH = record({"evidence_complete": B, "warning": NS, "sources_needing_attention": array(SOURCE)})
PROJECT = record({"name": S, "project_id": S, "lifecycle": S, "health": S, "target_completion_date": NS,
                  "open_risks": N, "open_issues": N})
ATTENTION = record({**HANDLE, "headline": NS, "severity": NS, "kind": NS, "why": NS},
                   {"projects": array(S), "next_step": NS, "decision_needed": B})
EVIDENCE = record({"source": S, "author": NS, "when": NS, "claim": NS, "quoted_source_data": NS},
                  {"source_reliability": {"type": ["number", "string", "null"]}})
DECISION = record({**HANDLE, "decision": S, "rationale": NS, "decided_by": NS, "decided_at": NS, "status": S},
                  {"approved_change": NO, "project": NS, "linked_proposal_ids": array(S), "originally_proposed": NO,
                   "evidence_came_from": array(S), "follow_through": O, "replaced_an_earlier_decision": B})
CASE = record({"id": S, "summary": S}, {"org_id": S, "reporter_id": S, "priority": S, "created_at": S,
              "response_due_at": NS, "first_human_response_at": NS, "resolved_at": NS, "response_cycle": N})
REVIEW = record({"id": S, "organization_id": S, "series_id": S, "revision": N, "status": S, "title": S,
                 "snapshot_hash": S, "snapshot": O, "notice": S, "web_path": S},
                {"published_at": NS, "prepared_at": S, "period_start": S, "period_end": S,
                 "exports_enabled": B, "latest_path": S, "prepared_by_label": NS})
RISK = record({"risk_description": NS, "severity": NS, "suggested_action": NS})
ISSUE = record({"issue_description": NS, "severity": NS, "suggested_action": NS})
MILESTONE = record({"id": S, "name": NS, "target_date": NS, "status": NS, "owner": NS})
PROJECT_STATUS = record({
    "project_status_version": {"const": 1}, **IDENTITY, "project_id": S, "name": S, "health": S,
    "status_summary": NS, "status_as_of": NS, "target_completion_date": NS, "status_stale": B,
    "loaded_at": S, "web_path": S, "source_health": HEALTH,
    "open_risks": array(RISK), "open_issues": array(ISSUE), "risk_count": N, "issue_count": N,
    "milestones": array(MILESTONE), "milestone_count": N, "decisions": array(DECISION), "decision_count": N,
    "attention": array(ATTENTION), "attention_count": N, "changes": array(DECISION), "change_count": N,
    "changes_since": NS, "changes_until": S, "changes_next_before_id": NS, "changes_page_offset": N,
    "changes_note": S, "note": S,
})
WORKSPACE = record({"workspace_version": {"const": 1}, **IDENTITY, "organization_name": S, "loaded_at": S,
                    "web_base": S, "can_suggest": B, "server_analysis_enabled": B, "triage": O, "reviews": O,
                    "attention": record({"items": array(ATTENTION), "note": S, "source_health": HEALTH}),
                    "support_cases": array(CASE), "help": O}, {"can_decide": B})
ERROR = record({"error": S}, {"retry_after_seconds": {"type": "integer", "minimum": 1}})
DUPLICATE = record({"duplicate": {"const": True}, "note": S})

SUCCESS = {
    "open_ondatrace": WORKSPACE,
    "what_needs_attention": record({"items": array(ATTENTION), "note": S, "source_health": HEALTH}),
    "get_attention_item": record({**IDENTITY, "headline": NS, "severity": NS, "kind": NS, "status": S, "why": NS,
        "next_step": NS, "projects": array(S), "confidence": {"type": ["number", "string", "null"]},
        "proposed_change": NO, "how_it_was_connected": array(record({"step": S, "basis": S})),
        "facts": array(record({"label": S, "detail": NS}, {"severity": NS})), "evidence": array(EVIDENCE), "note": S},
        {"downstream_impact": NO, "jira_date_check": O, "can_record_jira_reply": B}),
    "list_projects": record({**IDENTITY, "projects": array(PROJECT)}),
    "get_project_status": PROJECT_STATUS,
    "get_source_health": record({"evidence_complete": B, "sources_checked": N, "sources_needing_attention": N,
                                  "warning": NS, "sources": array(SOURCE)}),
    "get_decision_history": record({"decisions": array(DECISION), "note": S}),
    "get_fact_history": record({"quoted_source_data": record({"revisions": array()}), "note": S}),
    "get_my_support_cases": array(CASE),
    "get_support_case": record({**IDENTITY, "case": CASE, "events": array(), "newest_first": B,
                                 "next_before_event_id": NS, "web_path": S, "note": S}),
    "get_product_help": record({"query": S, "articles": array(), "matched": B, "support_email": S,
                                 "email_url": S, "portal_url": S, "ticket_created": B, "notice": S}),
    "list_portfolio_reviews": record({"reviews": array(), "next_before_id": NS}),
    "get_portfolio_review": REVIEW,
    "get_latest_portfolio_review": REVIEW,
    "prepare_portfolio_review": REVIEW,
    "get_triage_status": record({"pending": N, "leased": N, "oversized": N, "chunked": N,
        "oldest_pending_at": NS, "last_completed_at": NS, "by_source_kind": O, "lease_minutes": N,
        "maximum_source_characters": N, "maximum_chunk_characters": N, "chunk_overlap_characters": N, "note": S}),
    "get_triage_targets": record({"project": O, "tasks": array(), "next_after_task_id": NS}),
    "claim_triage_updates": record({"items": array(), "note": S}, {"batch_id": S, "expires_at": S, "expired": B}),
    "read_triage_chunk": {"oneOf": [record({"lease_id": S, "source_kind": {"const": kind}, key: S,
        "source_revision": S, "chunk": O, "delivered_chunks": array(N), "next_chunk_index": NI,
        "quoted_source_data": O, "note": S}) for kind, key in (("inbox", "message_id"), ("meeting", "meeting_id"))]},
    "submit_triage_result": record({"triaged": B, "lease_id": S, "proposal_ids": array(S), "outcome": S, "note": S}),
    "read_portfolio_sources": record({"snapshot": S, "source_count": N, "rules": S, "report_format": O,
        "how_to_report": S, "quoted_source_data": O, "note": S}, {"reviewing": S}),
    "submit_portfolio_findings": record({"filed": B, "open_findings": N, "resolved": N, "not_accepted": N,
        "held_back": O, "facts_remembered": N, "note": S}, {"duplicate": B}),
    "submit_host_evidence": record({"saved": B, "evidence_id": S, "duplicate": B,
        "audience": S, "verification_status": S, "source_coverage": S, "note": S}, {"in_project_memory": B}),
    "list_host_evidence": record({"items": array(record({"evidence_id": S, "project_id": S,
        "host": S, "provider": S, "quoted_source_data": S, "verification_status": S},
        {"source_id": NS, "source_url": NS, "occurred_at": NS, "submitted_at": S})),
        "audience": S, "source_coverage": S, "note": S}),
    "delete_host_evidence": record({"deleted": B, "note": S}),
    "add_signal": record({"added": B, "signal_id": S, "note": S}),
    "propose_change": record({"proposed": B, "proposal_id": S, "note": S},
                              {"change": S, "evidence_attached": N, "downstream_impact": O}),
    "record_jira_date_reply": record({**IDENTITY, "finding_id":S, "request_id":S, "outcome":S}),
    "prepare_followup_message": record({**IDENTITY, "draft_id":S, "transport":S, "destination":S, "subject":S, "body":S, "status":S}),
    "send_followup_message": record({**IDENTITY, "draft_id":S, "transport":S, "destination":S, "status":S}),
    "calendar_invite_link": record({**IDENTITY, "provider":S, "url":S, "invitees":array(S)}),
    "schedule_followup_meeting": record({**IDENTITY, "request_id":S, "status":S, "join_url":NS, "invitations":O}),
    "get_smartsheet_permissions": record({**IDENTITY,"finding_id":S,"plans":array(),"more_plans":B}),
    "forecast_date": record({**IDENTITY, "project_id": S, "mode": S, "current_date": S, "new_date": S},
                            {"proposal_id": S, "impact": O, "changed_by": S}),
    "request_date_check": record({**IDENTITY, "finding_id": S, "recipient_id": S, "review_id": S, "request_id": S}),
    "decide_proposal": record({"proposal_id": S, "status": S, "applied": B, "message": S}),
    "rate_item": record({"rating_saved": B}),
    "schedule_review": record({"scheduled": B, "review_id": S, "review_at": S}),
    "create_project": record({"created": B, "project_id": S, "name": S, "note": S}),
    "create_support_case": CASE,
    "add_support_case_detail": record({"saved": B, "case_id": S, "event_id": S, "recorded_at": S, "note": S}),
}
REPLAY_TOOLS = {"add_signal", "rate_item", "schedule_review", "decide_proposal", "forecast_date", "submit_host_evidence", "delete_host_evidence"}


def decoded_schema(tool: str) -> dict:
    success = SUCCESS[tool]
    if success.get("type") == "object":
        success = {**success, "not": {"required": ["error"]}}
    branches = [success, ERROR]
    if tool in REPLAY_TOOLS:
        branches.append(DUPLICATE)
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "anyOf": branches}
