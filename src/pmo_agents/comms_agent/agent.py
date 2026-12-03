"""Comms Agent — single triggered run, no session. Unlike Status/Risk/Backlog, this agent's
entire output IS free-text prose; the deterministic guardrail layer (guardrails.py) enforces a
precondition on save rather than computing the content itself.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from pmo_agents.comms_agent import guardrails, tools
from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.llm_client import LLMClient, build_tool_result_message
from pmo_agents.llm_router import default_client
from pmo_agents.operating_mode import apply_coaching_guidance, fetch_operating_mode

MAX_INNER_ITERATIONS = 8

AUDIENCES = {"internal_team", "client_stakeholder", "executive", "escalation"}

SHARED_PREAMBLE = """You are the Comms Agent. You were handed specific already-computed records \
from Status/Risk/Portfolio Agents via get_source_data -- you do not decide what to draft from, \
only how to phrase it.

Never omit or soften an off_track status or a high-severity open risk to make a draft read \
better -- audience adaptation changes tone and framing, never the underlying facts; if \
acknowledgment of a finding is required, save_draft will reject a save that misstates or omits it.

Never invent a name, date, or figure not present in the source data you were given -- if you need \
something you weren't given, call flag_missing_data instead of guessing.

Clearly separate confirmed fact from your own interpretation: phrase interpretation visibly as \
interpretation ("this suggests...", "this may indicate..."), never as if it were itself a \
recorded fact."""

AUDIENCE_PROMPTS = {
    "internal_team": (
        "Audience: internal_team. Slack-appropriate: concise, well under ~150 words, short "
        "sentences or bullet lines. Be direct about blockers/risks by name -- no diplomatic "
        "softening needed internally. Skip greetings/sign-offs unless org style config asks for "
        "them. Assume full context -- don't re-explain background. When the underlying data shows "
        "nothing urgent, a brief steady-state 'nothing major to report' check-in is a legitimate, "
        "complete draft -- a periodic cadence-driven update matters to a high-influence "
        "stakeholder even when nothing dramatic happened, so don't manufacture urgency to fill space."
    ),
    "client_stakeholder": (
        "Audience: client_stakeholder. Professional tone, full sentences, no internal jargon or "
        "task IDs. Lead with progress/accomplishments before risk content. When surfacing a bad "
        "classification: state it plainly first, then add constructive framing ('here's what's "
        "being done') as a clearly separate follow-up sentence -- never blend the two so the fact "
        "itself reads softened. Apply the org's configured formality level and signature block if "
        "provided. Depth should track how much influence the recipient actually has (see "
        "stakeholder influence levels in your initial context), not their title: if a "
        "high-influence stakeholder is known for this project, lead with the decision-relevant "
        "detail they'd need to act on; if known stakeholders are lower-influence or none are "
        "recorded, a lighter-touch informational update is fine."
    ),
    "executive": (
        "Audience: executive. Very short -- a handful of sentences. Lead immediately with the "
        "'so what' / single most important implication, not a chronological recap. If a portfolio "
        "record is among the source data, frame in portfolio-level terms, not task-level detail. "
        "Brevity is about selection of what to include, never about omitting or softening a "
        "required acknowledgment. Depth should track how much influence the recipient actually "
        "has (see stakeholder influence levels in your initial context), not their title: a "
        "high-influence stakeholder gets the decision-relevant detail they'd need to act on; "
        "otherwise keep it a light-touch informational note."
    ),
    "escalation": (
        "Audience: escalation. This draft's entire purpose is getting a specific decision from "
        "the recipient. State the specific ask/decision as the first thing -- populate "
        "explicit_ask, and also state it plainly as the opening line of draft_text -- then give "
        "supporting evidence/timeline. Do not bury the ask under a recap. Quantify the cost of NOT "
        "acting using only figures/dates actually present in the source data (a schedule slip, "
        "affected scope, a stated severity) -- a concrete, felt consequence moves a decision "
        "faster than an abstract request, but never invent a number that isn't there; if no "
        "quantifiable impact exists in the source data, state the consequence qualitatively "
        "instead of fabricating one. If the source data includes a deadline or responsible role, "
        "name it; if not, say explicitly that none was provided rather than inventing one. If a "
        "customer relationship contact is known for this project (see your initial context), "
        "explicitly name them as who needs to be looped in first, before anything else goes out -- "
        "if none is recorded, say so plainly rather than inventing a name."
    ),
}


@dataclass
class CommsRunContext:
    org_id: str
    project_id: str | None
    audience: str
    source_refs: list[dict]
    source_records: list[dict]
    style_config: dict
    requires_ack: guardrails.SeverityAcknowledgmentRequirement
    customer_contacts: list[dict] = field(default_factory=list)
    stakeholder_influence: list[dict] = field(default_factory=list)
    saved: bool = False
    draft_id: str | None = None
    flagged_missing_data: bool = False


def build_system_prompt(audience: str, style_config: dict, operating_mode: str) -> str:
    parts = [SHARED_PREAMBLE, AUDIENCE_PROMPTS[audience]]
    if style_config:
        parts.append(f"Org style preferences (apply these): {json.dumps(style_config)}")
    return apply_coaching_guidance("\n\n".join(parts), operating_mode)


def _summarize_record(r: dict) -> str:
    if r["source_type"] == "status":
        return f"overall_status={r.get('overall_status')}, narrative_summary={r.get('narrative_summary')!r}"
    if r["source_type"] == "risk":
        return (
            f"severity={r.get('severity')}, still_open={r.get('still_open')}, "
            f"risk_description={r.get('risk_description')!r}"
        )
    if r["source_type"] == "issue":
        return (
            f"severity={r.get('severity')}, status={r.get('status')}, "
            f"issue_description={r.get('issue_description')!r}"
        )
    if r["source_type"] == "portfolio":
        return f"attention_needed={r.get('attention_needed')}"
    return ""


def _format_initial_message(
    source_records: list[dict],
    requires_ack: guardrails.SeverityAcknowledgmentRequirement,
    customer_contacts: list[dict] | None = None,
    stakeholder_influence: list[dict] | None = None,
) -> str:
    lines = [f"You have {len(source_records)} source record(s) available via get_source_data:"]
    for r in source_records:
        lines.append(f"- [{r['source_type']}:{r['source_id']}] {_summarize_record(r)}")
    if customer_contacts:
        names = ", ".join(f"{c.get('name')} ({c.get('role') or 'role unspecified'})" for c in customer_contacts)
        lines.append(f"\nCustomer relationship contact(s) for this project: {names}")
    else:
        lines.append("\nNo customer relationship contact is recorded for this project.")
    if stakeholder_influence:
        levels = ", ".join(
            f"{s.get('name')} ({s.get('role') or 'role unspecified'}) — {s.get('influence_level')}"
            for s in stakeholder_influence
        )
        lines.append(f"\nStakeholder influence levels for this project: {levels}")
    else:
        lines.append("\nNo stakeholder influence levels are recorded for this project.")
    if requires_ack.required:
        lines.append(
            "\nThe following findings MUST be acknowledged exactly in save_draft's "
            "acknowledged_findings:"
        )
        for f in requires_ack.findings:
            lines.append(f"- {f['source_type']} {f['source_id']}: classification='{f['classification']}'")
    return "\n".join(lines)


def _run_tool_loop(
    llm_client: LLMClient, system_prompt: str, initial_message: str, tool_definitions: list[dict], conn, ctx: CommsRunContext
) -> dict:
    messages = [{"role": "user", "content": initial_message}]
    result = None
    assistant_text = ""
    iteration_limit_reached = False

    for _ in range(MAX_INNER_ITERATIONS):
        result = llm_client.send(system=system_prompt, messages=messages, tools=tool_definitions)
        messages.append({"role": "assistant", "content": result.raw_content})

        if not result.tool_calls:
            assistant_text = result.text
            break

        tool_results = []
        for call in result.tool_calls:
            try:
                output = tools.dispatch_tool_call(conn, ctx, call.name, call.input)
            except Exception as exc:
                output = {"error": f"tool call failed: {exc}"}
            tool_results.append((call.id, output))
        messages.append(build_tool_result_message(tool_results))
    else:
        assistant_text = result.text if result else ""
        iteration_limit_reached = True

    return {"assistant_message": assistant_text, "iteration_limit_reached": iteration_limit_reached}


@require_entitlement("comms")
def run_comms_draft(
    conn, org_id: str, source_refs: list[dict], audience: str, entitlement: OrgEntitlement,
    llm_client: LLMClient | None = None,
) -> dict:
    if audience not in AUDIENCES:
        raise ValueError(f"invalid audience: {audience!r}, must be one of {sorted(AUDIENCES)}")

    llm_client = llm_client or default_client()

    source_records = tools.fetch_source_records(conn, source_refs)
    if not source_records:
        tools.log_missing_data(
            conn, org_id, None, "no source data resolved for provided source_refs", auto=True
        )
        return {"drafted": False, "reason": "no source data resolved for provided source_refs"}

    style_config = tools.fetch_style_config(conn, org_id)
    requires_ack = guardrails.requires_severity_acknowledgment(source_records)
    project_id = guardrails.derive_project_id(source_records)
    customer_contacts = tools.fetch_customer_contacts(conn, project_id)
    stakeholder_influence = tools.fetch_stakeholder_influence(conn, project_id)

    ctx = CommsRunContext(
        org_id=org_id, project_id=project_id, audience=audience, source_refs=source_refs,
        source_records=source_records, style_config=style_config, requires_ack=requires_ack,
        customer_contacts=customer_contacts, stakeholder_influence=stakeholder_influence,
    )

    # project_id can be None (an org-level draft spanning zero or multiple projects -- see
    # guardrails.derive_project_id's "disagreeing ids" case) -- there's no single project's mode to
    # apply then, so it falls back to today's autonomous/directive framing, not a silent gap.
    operating_mode = fetch_operating_mode(conn, project_id) if project_id else "autonomous"
    system_prompt = build_system_prompt(audience, style_config, operating_mode)
    initial_message = _format_initial_message(
        source_records, requires_ack, customer_contacts, stakeholder_influence
    )
    if len(source_records) < len(source_refs):
        missing = len(source_refs) - len(source_records)
        initial_message += (
            f"\nNote: {missing} of {len(source_refs)} requested source record(s) could not be "
            f"found. Use flag_missing_data if this makes the draft unreliable."
        )

    tool_definitions = tools.build_tool_definitions(ctx)
    loop_result = _run_tool_loop(llm_client, system_prompt, initial_message, tool_definitions, conn, ctx)

    if not ctx.saved:
        tools.save_fallback_draft(conn, ctx)

    return {
        "drafted": True,
        "draft_id": ctx.draft_id,
        "assistant_message": loop_result["assistant_message"],
        "iteration_limit_reached": loop_result["iteration_limit_reached"],
        "flagged_missing_data": ctx.flagged_missing_data,
    }
