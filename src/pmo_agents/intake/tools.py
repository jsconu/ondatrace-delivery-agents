"""Claude tool-use definitions and dispatch for Intake Agent's four tools.

Field-update contract (what the model must pass to `save_charter_draft`): scalar fields
(project_name, sponsor, problem_statement, target_completion_date, budget_estimate, budget_owner) use
`{"value": str|null, "confidence": "confirmed"|"inferred"|"unconfirmed"}`. List-type fields
(objectives, success_criteria, scope_in, scope_out, constraints, assumptions, known_risks) use
`{"items": [{"text": str, "confidence": ...}, ...]}` and are appended to, not replaced. Structured
list fields (milestones, stakeholders) use `{"items": [{...}]}` with their own per-item shape.
"""

from __future__ import annotations

from psycopg.types.json import Jsonb

from pmo_agents.intake.charter import (
    CharterState,
    FieldValue,
    ListItem,
    Milestone,
    Stakeholder,
    to_markdown,
    validate_for_finalization,
)
from pmo_agents.intake.contradiction import detect_contradiction
from pmo_agents.intake.session import IntakeSession

SCALAR_FIELDS = {
    "project_name", "sponsor", "problem_statement", "target_completion_date",
    "budget_estimate", "budget_owner",
}
LIST_ITEM_FIELDS = {
    "objectives",
    "success_criteria",
    "scope_in",
    "scope_out",
    "constraints",
    "assumptions",
    "known_risks",
}

TOOL_DEFINITIONS = [
    {
        "name": "save_charter_draft",
        "description": (
            "Save or update one or more charter fields extracted from the stakeholder's most "
            "recent answer(s). Call this after every meaningful answer, even a partial one."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "fields": {
                    "type": "object",
                    "description": (
                        "Mapping of charter field name to its extracted value. Scalar fields "
                        "(project_name, sponsor, problem_statement, target_completion_date, "
                        "budget_estimate, budget_owner) use {\"value\": <string or null>, \"confidence\": "
                        "\"confirmed\"|\"inferred\"|\"unconfirmed\"}. List fields (objectives, "
                        "success_criteria, scope_in, scope_out, constraints, assumptions, "
                        "known_risks) use {\"items\": [{\"text\": <string>, \"confidence\": "
                        "...}]} and are appended to existing items, never replace them. "
                        "milestones use {\"items\": [{\"name\",\"target_date\",\"owner\","
                        "\"status\",\"date_confidence\"}]}. stakeholders use {\"items\": "
                        "[{\"name\",\"role\",\"org\",\"contact_info\",\"is_customer_contact\","
                        "\"influence_level\"}]} -- is_customer_contact is a boolean, true for "
                        "whichever stakeholder(s) own the primary relationship with the "
                        "customer/end customer, false (the default) for everyone else, including "
                        "when unsure. influence_level is \"high\"|\"medium\"|\"low\", how much "
                        "this stakeholder can actually affect whether the project succeeds -- "
                        "independent of their title; omit/null when unassessed."
                    ),
                }
            },
            "required": ["fields"],
        },
    },
    {
        "name": "get_org_history",
        "description": (
            "Look up this organization's prior finalized project charters, for consistency of "
            "scope language with past projects."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "flag_contradiction",
        "description": (
            "Flag that the stakeholder's current answer contradicts something they said earlier "
            "in this same conversation. Call this as soon as you notice an inconsistency, "
            "including subtle ones in free text, and surface it to the stakeholder before "
            "finalizing."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "field": {"type": "string"},
                "prior_value": {"type": "string"},
                "new_value": {"type": "string"},
                "reasoning": {"type": "string"},
            },
            "required": ["field", "prior_value", "new_value", "reasoning"],
        },
    },
    {
        "name": "finalize_charter",
        "description": (
            "Lock the charter as finalized. Only call this once all required fields are either "
            "confirmed or explicitly marked unconfirmed."
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "offer_quick_replies",
        "description": (
            "Optionally call this ALONGSIDE your plain-text reply when the question you just "
            "asked has a small set of good, short, complete answers a stakeholder could click "
            "instead of typing -- e.g. yes/no, a short list of plausible values, or an explicit "
            "'not sure yet' option. Skip this entirely for genuinely open-ended questions (e.g. "
            "problem_statement, objectives) where no short canned answer would be honest."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "options": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 4,
                    "description": "Up to 4 short, literal reply texts the stakeholder could click.",
                }
            },
            "required": ["options"],
        },
    },
]


def charter_state_from_extracted(extracted_state: dict) -> CharterState:
    kwargs: dict = {}
    for field_name in SCALAR_FIELDS:
        data = extracted_state.get(field_name)
        if data:
            kwargs[field_name] = FieldValue(**data)
    for field_name in LIST_ITEM_FIELDS:
        data = extracted_state.get(field_name)
        if data:
            kwargs[field_name] = [ListItem(**item) for item in data.get("items", [])]
    milestones = extracted_state.get("milestones")
    if milestones:
        kwargs["milestones"] = [Milestone(**item) for item in milestones.get("items", [])]
    stakeholders = extracted_state.get("stakeholders")
    if stakeholders:
        kwargs["stakeholders"] = [Stakeholder(**item) for item in stakeholders.get("items", [])]
    return CharterState(**kwargs)


def _write_charter_to_projects(conn, project_id: str, charter: CharterState) -> None:
    intake_confidence = {
        name: getattr(charter, name).confidence
        for name in SCALAR_FIELDS
        if getattr(charter, name).confidence is not None
    }
    conn.execute(
        "UPDATE projects SET project_name = %s, sponsor = %s, problem_statement = %s, "
        "target_completion_date = %s, objectives = %s, success_criteria = %s, scope_in = %s, "
        "scope_out = %s, budget_estimate = %s, budget_owner = %s, constraints = %s, "
        "assumptions = %s, known_risks = %s, intake_confidence = %s WHERE id = %s",
        (
            charter.project_name.value,
            charter.sponsor.value,
            charter.problem_statement.value,
            charter.target_completion_date.value,
            Jsonb([i.model_dump() for i in charter.objectives]),
            Jsonb([i.model_dump() for i in charter.success_criteria]),
            Jsonb([i.model_dump() for i in charter.scope_in]),
            Jsonb([i.model_dump() for i in charter.scope_out]),
            charter.budget_estimate.value,
            charter.budget_owner.value,
            Jsonb([i.model_dump() for i in charter.constraints]),
            Jsonb([i.model_dump() for i in charter.assumptions]),
            Jsonb([i.model_dump() for i in charter.known_risks]),
            Jsonb(intake_confidence),
            project_id,
        ),
    )

    conn.execute("DELETE FROM project_milestones WHERE project_id = %s", (project_id,))
    for m in charter.milestones:
        conn.execute(
            "INSERT INTO project_milestones (project_id, name, target_date, owner, status) "
            "VALUES (%s, %s, %s, %s, %s)",
            (project_id, m.name, m.target_date, m.owner, m.status),
        )

    conn.execute("DELETE FROM project_stakeholders WHERE project_id = %s", (project_id,))
    for s in charter.stakeholders:
        conn.execute(
            "INSERT INTO project_stakeholders "
            "(project_id, name, role, org, contact_info, is_customer_contact, influence_level) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                project_id, s.name, s.role, s.org, Jsonb(s.contact_info),
                s.is_customer_contact, s.influence_level,
            ),
        )


def _save_charter_draft(conn, session: IntakeSession, tool_input: dict) -> dict:
    fields = tool_input.get("fields", {})
    auto_flagged = []

    for field_name, field_data in fields.items():
        if field_name in SCALAR_FIELDS:
            prior = session.extracted_state.get(field_name)
            prior_value = prior.get("value") if prior else None
            new_value = field_data.get("value")
            if prior_value and new_value:
                contradiction = detect_contradiction(
                    field_name, prior_value, new_value, {"type": "text"}
                )
                if contradiction:
                    entry = {
                        "field": contradiction.field,
                        "prior_value": contradiction.prior_value,
                        "new_value": contradiction.new_value,
                        "reason": contradiction.reason,
                        "source": "auto",
                    }
                    session.contradictions.append(entry)
                    auto_flagged.append(entry)
            session.extracted_state[field_name] = field_data
        elif field_name in LIST_ITEM_FIELDS:
            existing = session.extracted_state.setdefault(field_name, {"items": []})
            existing["items"].extend(field_data.get("items", []))
        elif field_name in ("milestones", "stakeholders"):
            existing = session.extracted_state.setdefault(field_name, {"items": []})
            existing["items"].extend(field_data.get("items", []))

    charter = charter_state_from_extracted(session.extracted_state)
    _write_charter_to_projects(conn, session.project_id, charter)

    return {"saved_fields": list(fields.keys()), "auto_flagged_contradictions": auto_flagged}


def _get_org_history(conn, session: IntakeSession) -> dict:
    rows = conn.execute(
        "SELECT project_name, objectives, scope_in, scope_out FROM projects "
        "WHERE org_id = %s AND status = 'finalized' AND id != %s "
        "ORDER BY finalized_at DESC LIMIT 5",
        (session.org_id, session.project_id),
    ).fetchall()
    return {"prior_projects": [dict(row) for row in rows]}


def _flag_contradiction(conn, session: IntakeSession, tool_input: dict) -> dict:
    entry = {
        "field": tool_input["field"],
        "prior_value": tool_input["prior_value"],
        "new_value": tool_input["new_value"],
        "reason": tool_input.get("reasoning", ""),
        "source": "model",
    }
    session.contradictions.append(entry)
    return {"flagged": True}


def _finalize_charter(conn, session: IntakeSession) -> dict:
    charter = charter_state_from_extracted(session.extracted_state)
    open_questions = validate_for_finalization(charter)

    if open_questions:
        session.open_questions = [q.model_dump() for q in open_questions]
        return {
            "finalized": False,
            "open_questions": session.open_questions,
        }

    session.status = "completed"
    session.open_questions = []
    conn.execute(
        "UPDATE projects SET status = 'finalized', finalized_at = now() WHERE id = %s",
        (session.project_id,),
    )
    conn.execute(
        "INSERT INTO orchestration_log (org_id, event_type, routing_decision) "
        "VALUES (%s, 'handoff_stub', %s)",
        (
            session.org_id,
            Jsonb(
                {
                    "target_agent": "status",
                    "project_id": session.project_id,
                    "note": "Status Agent not implemented yet — charter finalized, no live handoff",
                }
            ),
        ),
    )
    return {
        "finalized": True,
        "charter_markdown": to_markdown(charter),
    }


def _offer_quick_replies(session: IntakeSession, tool_input: dict) -> dict:
    """A pure UI hint -- never touches charter data. Trims to at most 4 non-blank options; the
    caller (run_intake_turn) resets session.quick_replies to [] at the start of every turn, so
    this only ever reflects what the model offered THIS turn, never a stale prior set."""
    options = [str(o).strip() for o in tool_input.get("options", []) if str(o).strip()][:4]
    session.quick_replies = options
    return {"offered": options}


def dispatch_tool_call(conn, session: IntakeSession, tool_name: str, tool_input: dict) -> dict:
    if tool_name == "save_charter_draft":
        return _save_charter_draft(conn, session, tool_input)
    if tool_name == "get_org_history":
        return _get_org_history(conn, session)
    if tool_name == "flag_contradiction":
        return _flag_contradiction(conn, session, tool_input)
    if tool_name == "finalize_charter":
        return _finalize_charter(conn, session)
    if tool_name == "offer_quick_replies":
        return _offer_quick_replies(session, tool_input)
    raise ValueError(f"unknown tool: {tool_name}")
