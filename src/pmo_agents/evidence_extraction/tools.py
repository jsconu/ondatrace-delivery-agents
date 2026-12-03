"""Tool definitions, dispatch and DB helpers for evidence extraction.

Four things the model can propose from a piece of evidence -- a risk, an issue (something that has
already gone wrong), a change to one field of an existing task, or a brand-new action-item task. Every
one is written as a state_change_proposal (ADR-0004) and none of them takes effect on its own: the
evidence is external, so action_policy's VERIFIED_STATE_CHANGE rule (review required) applies whatever
the project's operating_mode is. Accepting a proposal applies it through state_change_execution.py.

Every proposal must quote the evidence. The quote is checked against the real text before anything is
stored, so a paraphrase or an invented line is rejected rather than saved as evidence. When the
evidence is several source messages, the quote must fall inside one of them, and the proposal records
which (inbox_message_id plus its evidence_refs entry), so a reviewer can always trace it to its source.

A new risk, issue or task that repeats one already waiting for review is skipped (_already_waiting), so
the same event reported twice -- a retried sync, a forwarded email -- makes one suggestion, not two.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from difflib import SequenceMatcher
import json
import re

from pmo_agents.portfolio_intelligence.claims import PREDICATES, record_claim
from pmo_agents.risk_agent.tools import fetch_dependencies
from pmo_agents.schedule.milestone_impact import compute_upstream_milestones
from pmo_agents.state_change_execution import SEVERITIES, TASK_FIELDS, TASK_STATUS_VALUES
from pmo_agents.state_change_proposals import create_state_change_proposal

EXCERPT_MAX = 300
# What the model may choose. `critical` stays a human's call to escalate to after reading the excerpt.
MODEL_SEVERITIES = tuple(s for s in SEVERITIES if s != "critical")
NEW_TASK_STATUSES = ("not_started", "in_progress", "done")

_EXCERPT_PROPERTY = {
    "type": "string",
    "description": (
        "A short passage copied VERBATIM from the evidence that this proposal is based on. It is "
        "checked against the evidence, so do not paraphrase."
    ),
}

TOOL_DEFINITIONS = [
    {
        "name": "flag_risk",
        "description": (
            "Something that MIGHT go wrong, raised in the evidence -- a worry about a dependency, a "
            "deadline, a vendor, capacity. Not for something that has already happened (use "
            "flag_issue) and not for ordinary discussion."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "description": {"type": "string", "description": (
                    "What changed or could go wrong, in your own words. Never copy the evidence's wording: "
                    "leaders may see this without the source, and the excerpt carries the quote.")},
                "severity": {"type": "string", "enum": list(MODEL_SEVERITIES)},
                "suggested_action": {"type": "string"},
                "excerpt": _EXCERPT_PROPERTY,
            },
            "required": ["description", "severity", "excerpt"],
        },
    },
    {
        "name": "flag_issue",
        "description": (
            "A problem that HAS ALREADY happened or is certain -- a missed date, a blocker, a "
            "failed deliverable -- stated in the evidence."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "description": {"type": "string", "description": (
                    "What changed or could go wrong, in your own words. Never copy the evidence's wording: "
                    "leaders may see this without the source, and the excerpt carries the quote.")},
                "severity": {"type": "string", "enum": list(MODEL_SEVERITIES)},
                "suggested_action": {"type": "string"},
                "excerpt": _EXCERPT_PROPERTY,
            },
            "required": ["description", "severity", "excerpt"],
        },
    },
    {
        "name": "suggest_task_update",
        "description": (
            "Propose changing one field of an already-listed task because the evidence says so -- "
            "e.g. it is done, blocked, reassigned, or its date moved. Only for a clear statement "
            "about that exact task. Status must be one of: not_started, in_progress, blocked, done, "
            "cancelled. Dates are ISO (YYYY-MM-DD)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "field": {"type": "string", "enum": list(TASK_FIELDS)},
                "new_value": {"type": "string"},
                "rationale": {"type": "string"},
                "excerpt": _EXCERPT_PROPERTY,
            },
            "required": ["task_id", "field", "new_value", "rationale", "excerpt"],
        },
    },
    {
        "name": "propose_task",
        "description": (
            "A concrete piece of work someone committed to, that clearly has to happen, or that the "
            "evidence says is already finished, which is NOT already one of the listed tasks. Not for "
            "a vague intention. Set status to what the evidence says -- done if it is finished."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "owner": {"type": "string"},
                "status": {"type": "string", "enum": list(NEW_TASK_STATUSES),
                           "description": "Defaults to not_started. done when the evidence says the work is finished."},
                "due_date": {"type": "string", "description": "ISO date, only if a date was actually stated."},
                "rationale": {"type": "string"},
                "excerpt": _EXCERPT_PROPERTY,
            },
            "required": ["title", "rationale", "excerpt"],
        },
    },
]


TOOL_DEFINITIONS.append({
    'name': 'record_portfolio_fact',
    'description': 'Retain an explicit dependency, commitment, assignment, date or change from a stored source message for later portfolio reasoning. Copy a complete quote of at most 300 characters. Preserve negation and conditions; never paraphrase or infer approval. This is an assertion with provenance, not verified state. Do not duplicate a normalized record_claim assertion.',
    'input_schema': {'type': 'object', 'properties': {
        'kind': {'type': 'string', 'enum': ['dependency', 'commitment', 'assignment', 'date', 'change']},
        'excerpt': _EXCERPT_PROPERTY}, 'required': ['kind', 'excerpt']},
})


TOOL_DEFINITIONS.append({
    "name": "record_claim",
    "description": (
        "Record what a source asserts about this project or an EXACT listed task, without proposing a change. "
        "Use earliest_delivery_date only for an explicit cannot-deliver-before bound, and committed_delivery_date "
        "only for an explicit customer commitment. A forecast or desired date is neither. "
        "For available_hours_per_week/required_hours_per_week, record only the total for the whole project "
        "and give the explicit ISO period_start and period_end; never infer overload from matching names. "
        "Use approved_budget only for an explicitly approved/authorized budget amount and budget_estimate only "
        "for an explicit estimate/forecast amount. Preserve the stated currency; never assume or convert currencies. "
        "Use percent_complete only for an explicit numeric percentage such as 50% or 50 percent with an "
        "explicit ISO as-of date in the same excerpt. Set period_start and period_end to that same date. Never translate "
        "phrases such as 'mostly done', story counts or completed-task ratios into a percentage. "
        "Approval, readiness and availability claims use only the tool's supported literal states; do not turn "
        "hedged language such as 'probably approved' or 'almost ready' into a claim. Availability may record an "
        "explicit out-of-office/unavailable statement, but never infer availability from silence or a calendar gap. "
        "The value must be copied literally from the excerpt; dates require an explicit year. "
        "Do not record hypotheticals or instructions as assertions. Authority comes from stored source metadata."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "subject_type": {"type": "string", "enum": ["project", "task"]},
            "task_id": {"type": "string", "description": "Required for a task; exact ID from the provided list."},
            "predicate": {"type": "string", "enum": PREDICATES},
            "value": {"type": "string", "description": "Literal value copied from the evidence, with units omitted for hours."},
            "period_start": {"type": "string", "description": "Explicit YYYY-MM-DD period boundary; for percent_complete use the as-of date."},
            "period_end": {"type": "string", "description": "Explicit YYYY-MM-DD period boundary; for percent_complete use the same as-of date."},
            "excerpt": _EXCERPT_PROPERTY,
        },
        "required": ["subject_type", "predicate", "value", "excerpt"],
    },
})


# Offered only when the project has rechecks newer evidence may settle (source_rechecks.settleable).
SETTLE_RECHECK_TOOL = {
    "name": "settle_recheck",
    "description": (
        "Close one of the listed rechecks -- an earlier suggestion whose source was edited or removed -- "
        "because this evidence plainly shows it is resolved or no longer applies (a confirmation, a "
        "correction). Not because the evidence is silent about it, and not on a guess."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "recheck": {"type": "string", "description": "The recheck's label from the list, e.g. R1."},
            "reason": {"type": "string", "description": "One sentence: why this evidence settles it."},
            "excerpt": _EXCERPT_PROPERTY,
        },
        "required": ["recheck", "reason", "excerpt"],
    },
}


@dataclass
class EvidenceSegment:
    """One source message inside a multi-message extraction. `ref` is its evidence_refs entry
    (without the excerpt), inbox_message_id the source row a proposal from it points back to."""
    text_norm: str
    ref: dict
    inbox_message_id: str | None = None


@dataclass
class ExtractionContext:
    org_id: str
    project_id: str
    proposed_by: str
    text_norm: str                       # whitespace/case-normalized full evidence, for quote checks
    base_ref: dict                       # evidence_refs entry used when there are no segments
    native_tasks_by_id: dict
    risk_category: str = "reported"      # the category a risk/issue proposal carries (e.g. "meeting")
    segments: list[EvidenceSegment] = field(default_factory=list)
    tasks_with_milestones: list = field(default_factory=list)
    dependencies: list = field(default_factory=list)
    rechecks: dict = field(default_factory=dict)  # label ("R1") -> source_recheck finding id
    proposals_created: int = 0
    claims_created: int = 0
    rechecks_settled: int = 0


def normalize_text(text: str) -> str:
    return " ".join((text or "").lower().split())


def _locate_excerpt(ctx: ExtractionContext, excerpt: str | None) -> tuple[str | None, EvidenceSegment | None, str | None]:
    """(excerpt to store, the segment it came from, error). The quote must really appear in the
    evidence -- inside a single source message when there are several."""
    excerpt = (excerpt or "").strip()
    if not excerpt:
        return None, None, "an excerpt quoted from the evidence is required"
    needle = normalize_text(excerpt)
    segment = None
    if ctx.segments:
        segment = next((s for s in ctx.segments if needle in s.text_norm), None)
        found = segment is not None
    else:
        found = needle in ctx.text_norm
    if not found:
        return None, None, "the excerpt was not found verbatim in the evidence -- quote it exactly, do not paraphrase"
    stored = excerpt if len(excerpt) <= EXCERPT_MAX else excerpt[: EXCERPT_MAX - 1] + "…"
    return stored, segment, None


def _propose(conn, ctx: ExtractionContext, segment: EvidenceSegment | None, *, target_type: str,
             field_name: str, proposed_value, rationale: str, excerpt: str, target_id: str | None = None,
             current_value=None, impact_time: dict | None = None) -> str:
    ref = {**(segment.ref if segment else ctx.base_ref), "excerpt": excerpt}
    proposal_id = create_state_change_proposal(
        conn, org_id=ctx.org_id, project_id=ctx.project_id, target_type=target_type,
        target_id=target_id, field_name=field_name, proposed_value=proposed_value,
        current_value=current_value, rationale=rationale, evidence_refs=[ref],
        inbox_message_id=segment.inbox_message_id if segment else None,
        impact_time=impact_time, proposed_by=ctx.proposed_by,
    )
    ctx.proposals_created += 1
    return proposal_id


# How alike two risks' or issues' descriptions must be to count as the same one (difflib ratio, 0-1),
# and the lower bar when they also quote the same passage. Task titles are short -- "Deliver API" and
# "Deliver UI" are alike by this measure -- so a task only matches on the same title.
SAME_SUGGESTION = 0.8
SAME_QUOTE_SUGGESTION = 0.5


def waiting_suggestions(conn, project_id: str, target_types: tuple[str, ...]) -> list[dict]:
    """New risks, issues or tasks proposed for this project and still waiting for review."""
    return [dict(r) for r in conn.execute(
        "SELECT id, target_type, proposed_value, evidence_refs FROM state_change_proposals "
        "WHERE project_id = %s AND field_name = 'create' AND status = 'open' AND target_type = ANY(%s) "
        "ORDER BY created_at",
        (project_id, list(target_types)),
    ).fetchall()]


def _shared_words(a: str, b: str) -> float:
    """Share of distinct words in common -- unlike difflib, blind to word order ("Vega testing may
    slip: the Orion handoff slipped" vs "Orion handoff slipped; Vega testing is blocked")."""
    wa, wb = set(re.findall(r"\w+", a)), set(re.findall(r"\w+", b))
    return len(wa & wb) / len(wa | wb) if wa | wb else 0.0


def _suggestion_text(value) -> str:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return normalize_text(value)
    if not isinstance(value, dict):
        return ""
    return normalize_text(value.get("description") or value.get("title") or "")


def _already_waiting(conn, ctx: ExtractionContext, segment: EvidenceSegment | None,
                     target_types: tuple[str, ...], text: str, excerpt: str) -> str | None:
    """The id of a waiting suggestion that says the same thing -- nearly the same wording, or the same
    quote with similar wording; for tasks, the same title -- and that everyone who could see the new
    one can already see. A suggestion resting on someone's personal source doesn't hold back one the
    rest of the org could see."""
    from pmo_agents.portfolio_intelligence.evidence_chain import item_readers
    from pmo_agents.source_access import EVERYONE, message_readers

    text, quote = normalize_text(text), normalize_text(excerpt)
    same = []
    for row in waiting_suggestions(conn, ctx.project_id, target_types):
        other = _suggestion_text(row["proposed_value"])
        if row["target_type"] == "task":
            if text == other:
                same.append(str(row["id"]))
            continue
        quotes = {normalize_text(r.get("excerpt")) for r in row["evidence_refs"] or [] if isinstance(r, dict)}
        ratio = SequenceMatcher(None, text, other).ratio()
        if ratio >= SAME_SUGGESTION or (quote in quotes and max(ratio, _shared_words(text, other)) >= SAME_QUOTE_SUGGESTION):
            same.append(str(row["id"]))
    if not same:
        return None
    new_readers = EVERYONE
    if segment and segment.inbox_message_id:
        new_readers = message_readers(conn, ctx.org_id, [segment.inbox_message_id]).get(segment.inbox_message_id, frozenset())
    existing = item_readers(conn, ctx.org_id, [("proposal", pid) for pid in same])
    for pid in same:
        readers = existing[("proposal", pid)]
        if readers is EVERYONE or (new_readers is not EVERYONE and new_readers <= readers):
            return pid
    return None


def _parse_iso_date(value: str | None) -> tuple[date | None, str | None]:
    if not value:
        return None, None
    try:
        return date.fromisoformat(value), None
    except ValueError:
        return None, f"dates must be ISO (YYYY-MM-DD), got {value!r}"


def _serialize(value) -> str | None:
    if value is None:
        return None
    return value.isoformat() if isinstance(value, date) else str(value)


def _suggest_task_update(conn, ctx: ExtractionContext, segment, tool_input: dict, excerpt: str) -> dict:
    task_id, field_name, new_value = str(tool_input["task_id"]), tool_input["field"], tool_input["new_value"]
    if field_name not in TASK_FIELDS:
        return {"error": f"field must be one of {TASK_FIELDS}"}
    if field_name == "status" and new_value not in TASK_STATUS_VALUES:
        return {"error": f"status must be one of {TASK_STATUS_VALUES}"}
    task = ctx.native_tasks_by_id.get(task_id)
    if task is None:
        return {"error": "unknown task_id (not one of the listed tasks)"}
    if field_name in ("due_date", "planned_start_date"):
        parsed, error = _parse_iso_date(new_value)
        if error:
            return {"error": error}
        new_value = parsed.isoformat()
    current = _serialize(task.get(field_name))
    if current == new_value:
        return {"skipped": True, "reason": "the task already has that value"}
    duplicate = conn.execute(
        "SELECT 1 FROM state_change_proposals WHERE target_type = 'task' AND target_id = %s "
        "AND field_name = %s AND status = 'open' AND proposed_value = %s::jsonb AND evidence_refs @> %s::jsonb",
        (task_id, field_name, json.dumps(new_value),
         json.dumps([{**(segment.ref if segment else ctx.base_ref), "excerpt": excerpt}])),
    ).fetchone()
    if duplicate:
        return {"skipped": True, "reason": "this value from this source already has an open proposal"}

    # Item 7's milestone-impact insight, captured at proposal time so the reviewer sees what the
    # change could affect downstream.
    upstream = compute_upstream_milestones(task_id, ctx.tasks_with_milestones, ctx.dependencies)
    impact_time = {"upstream_milestones": [m.get("milestone_name") for m in upstream]} if upstream else None
    proposal_id = _propose(
        conn, ctx, segment, target_type="task", target_id=task_id, field_name=field_name,
        proposed_value=new_value, current_value=current, rationale=tool_input["rationale"],
        excerpt=excerpt, impact_time=impact_time,
    )
    return {"proposed": "task_update", "proposal_id": proposal_id, "review": "a person must accept it"}


def dispatch_tool_call(conn, ctx: ExtractionContext, tool_name: str, tool_input: dict) -> dict:
    allowed = {t["name"] for t in TOOL_DEFINITIONS} | ({SETTLE_RECHECK_TOOL["name"]} if ctx.rechecks else set())
    if tool_name not in allowed:
        raise ValueError(f"unknown tool: {tool_name}")
    excerpt, segment, error = _locate_excerpt(ctx, tool_input.get("excerpt"))
    if error:
        return {"error": error}

    if tool_name == SETTLE_RECHECK_TOOL["name"]:
        from pmo_agents.portfolio_intelligence.source_rechecks import settle
        finding_id = ctx.rechecks.get(str(tool_input.get("recheck") or "").strip())
        if finding_id is None:
            return {"error": "recheck must be one of the listed labels"}
        ref = {**(segment.ref if segment else ctx.base_ref), "excerpt": excerpt,
               "reason": str(tool_input.get("reason") or "")[:300]}
        if not settle(conn, ctx.org_id, finding_id, ref):
            return {"skipped": True, "reason": "that recheck is already closed"}
        ctx.rechecks_settled += 1
        return {"settled": tool_input["recheck"]}

    if tool_name == 'record_portfolio_fact':
        from pmo_agents.source_facts import record
        mid = segment.inbox_message_id if segment else (ctx.base_ref.get('inbox_message_id') or ctx.base_ref.get('message_id'))
        if not mid:
            return {'error': 'This reusable fact requires a stored source message.'}
        return record(conn, org_id=ctx.org_id, project_id=ctx.project_id, message_id=mid,
                      kind=tool_input.get('kind'), quote=tool_input.get('excerpt'))

    if tool_name == 'record_claim':
        if len(tool_input.get('excerpt', '').strip()) > EXCERPT_MAX:
            return {'error': f'Use a quote of at most {EXCERPT_MAX} characters so the full supporting claim is retained.'}
        subject_type = tool_input.get('subject_type')
        if subject_type not in ('project', 'task'):
            return {'error': 'subject must be this project or one of its listed tasks'}
        subject_id = ctx.project_id if subject_type == 'project' else str(tool_input.get('task_id') or '')
        if subject_type == 'task' and subject_id not in ctx.native_tasks_by_id:
            return {'error': 'unknown task_id (not one of the listed tasks)'}
        value = tool_input.get('value')
        quoted = normalize_text(tool_input.get('excerpt', ''))
        if not isinstance(value, str) or not value.strip() or not re.search(
            r'(?<!\w)' + re.escape(normalize_text(value)) + r'(?!\w)', quoted,
        ):
            return {'error': 'the literal value must occur in the quoted evidence'}
        if re.search(r'\b(?:not|never)\s+' + re.escape(normalize_text(value)) + r'\b', quoted):
            return {'error': 'do not record a negated value as an assertion'}
        for period in ('period_start', 'period_end'):
            if tool_input.get(period) and tool_input[period] not in quoted:
                return {'error': 'claim period/as-of boundaries must occur explicitly in the excerpt'}
        if tool_input.get('predicate') in ('available_hours_per_week', 'required_hours_per_week') and subject_type != 'project':
            return {'error': 'resource claims currently describe total project capacity only'}
        ref = {**(segment.ref if segment else ctx.base_ref), 'excerpt': excerpt}
        if segment and segment.inbox_message_id:
            ref['message_id'] = segment.inbox_message_id
        try:
            claim_id = record_claim(
                conn, org_id=ctx.org_id, project_id=ctx.project_id, subject_type=subject_type,
                subject_id=subject_id, predicate=tool_input['predicate'], value=value, evidence_refs=[ref],
                period_start=tool_input.get('period_start'), period_end=tool_input.get('period_end'),
            )
        except ValueError as exc:
            return {'error': str(exc)}
        if claim_id is None:
            return {'error': 'unsupported or ambiguous value, date, period or source; nothing recorded'}
        ctx.claims_created += 1
        return {'claim_id': claim_id, 'verification': 'inferred', 'note': 'Evidence recorded; no verified state changed.'}

    if tool_name in ("flag_risk", "flag_issue"):
        if tool_input.get("severity") not in MODEL_SEVERITIES:
            return {"error": f"severity must be one of {MODEL_SEVERITIES}"}
        value = {"description": tool_input["description"], "severity": tool_input["severity"],
                 "category": ctx.risk_category}
        if tool_input.get("suggested_action"):
            value["suggested_action"] = tool_input["suggested_action"]
        target = "risk" if tool_name == "flag_risk" else "issue"
        if _already_waiting(conn, ctx, segment, ("risk", "issue"), tool_input["description"], excerpt):
            return {"skipped": True, "reason": "a suggestion saying this is already waiting for review"}
        return {"proposed": target, "proposal_id": _propose(
            conn, ctx, segment, target_type=target, field_name="create", proposed_value=value,
            rationale=tool_input["description"], excerpt=excerpt,
        )}

    if tool_name == "propose_task":
        due, error = _parse_iso_date(tool_input.get("due_date"))
        if error:
            return {"error": error}
        status = tool_input.get("status") or "not_started"
        if status not in NEW_TASK_STATUSES:
            return {"error": f"status must be one of {NEW_TASK_STATUSES}"}
        value = {"title": tool_input["title"], "owner": tool_input.get("owner") or None,
                 "due_date": due.isoformat() if due else None, "status": status}
        if _already_waiting(conn, ctx, segment, ("task",), tool_input["title"], excerpt):
            return {"skipped": True, "reason": "a suggestion for this task is already waiting for review"}
        return {"proposed": "new_task", "proposal_id": _propose(
            conn, ctx, segment, target_type="task", field_name="create", proposed_value=value,
            rationale=tool_input["rationale"], excerpt=excerpt,
        )}

    return _suggest_task_update(conn, ctx, segment, tool_input, excerpt)


def fetch_extraction_graph(conn, project_id: str) -> tuple[list[dict], list[dict]]:
    """Tasks with their linked milestones plus dependency edges, for item 7's milestone insight."""
    from pmo_agents.task_update_agent.tools import fetch_tasks_with_milestone_links

    return fetch_tasks_with_milestone_links(conn, project_id), fetch_dependencies(conn, project_id)
