"""Retrospective Agent -- generates a one-time closing retrospective for a project once it's
closed (all deliverables formally accepted, Phase 24's close_project). Architecturally mirrors
digest/agent.py almost exactly: full-history data gathered deterministically in Python, one
compiled text blob, a bounded tool loop with exactly one save tool, a deterministic fallback save
guaranteeing exactly one row per run regardless of model behavior.

CLI-only trigger, confirmed with the user (Phase 34): the "Close project" webapp action stays a
pure, instant, zero-LLM-cost gate, unchanged -- generating the retrospective is a separate,
explicitly-triggered step, matching Digest/Project Signal's own "real API cost, never from a page
view" convention, so Intake remains the only page in this app that spends real API budget directly.
"""

from __future__ import annotations

from dataclasses import dataclass

from pmo_agents.backlog_ba.change_control import fetch_milestone_change_history
from pmo_agents.backlog_ba.tools import fetch_backlog_items
from pmo_agents.comms_agent.tools import fetch_comms_draft_history
from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.llm_client import LLMClient, build_tool_result_message
from pmo_agents.llm_router import default_client
from pmo_agents.retrospective_agent import tools
from pmo_agents.risk_agent.tools import fetch_issue_history, fetch_risk_history
from pmo_agents.status_agent.tools import fetch_milestones, fetch_status_history
from pmo_agents.task_update_agent.tools import fetch_task_update_history

MAX_INNER_ITERATIONS = 6

RETROSPECTIVE_SYSTEM_PROMPT = """You are generating a closing retrospective for a project that has \
just been formally closed (every deliverable accepted). You've been shown its full history: status \
snapshots over time, every risk and issue ever detected (open, resolved, or won't-fix), every \
applied task update, every comms draft, its milestones and any milestone change requests, and its \
accepted deliverables.

Ground rules:
1. Write a short overview of what happened over the project's life -- never invent a figure, date, \
or name not present in the data shown to you.
2. For lessons_learned: short, specific, standalone takeaways -- concretely what you'd tell a \
brand-new PM inheriting a similar project. Prefer 3-6 sharp, actionable lessons grounded in \
something that actually happened here over a longer list of generic platitudes.
3. If the project's history is too sparse to say anything specific and non-generic, return fewer \
lessons rather than padding.
4. Call save_retrospective exactly once, then stop."""


@dataclass
class RetrospectiveRunContext:
    project_id: str
    org_id: str
    saved: bool = False
    retrospective_id: str | None = None


def _format_initial_message(
    project_name: str, status_history: list[dict], risk_history: list[dict],
    issue_history: list[dict], task_update_history: list[dict], comms_history: list[dict],
    milestones: list[dict], backlog_items: list[dict], milestone_change_history: list[dict],
) -> str:
    lines = [f"Closing retrospective for project: {project_name!r}."]

    lines.append(f"\nStatus history ({len(status_history)} report(s)):")
    for s in status_history:
        lines.append(f"  [{s['created_at']}] {s['overall_status']} -- {s['narrative_summary']!r}")

    lines.append(f"\nRisk history ({len(risk_history)}):")
    for r in risk_history:
        state = "still open" if r["still_open"] else "closed"
        lines.append(f"  [{r['first_detected_date']}] ({r['severity']}, {state}) {r['risk_description']!r}")

    lines.append(f"\nIssue history ({len(issue_history)}):")
    for i in issue_history:
        lines.append(f"  [{i['first_detected_date']}] ({i['severity']}, {i['status']}) {i['issue_description']!r}")

    lines.append(f"\nApplied task updates ({len(task_update_history)}):")
    for u in task_update_history:
        lines.append(
            f"  [{u['created_at']}] {u['task_title']!r} {u['field']} "
            f"{u['previous_value']} -> {u['new_value']} ({u['status']})"
        )

    lines.append(f"\nComms drafts sent ({len(comms_history)}):")
    for c in comms_history:
        lines.append(f"  [{c['created_at']}] {c['audience']} ({c['approval_status']}): {c['draft_text']!r}")

    lines.append(f"\nMilestones ({len(milestones)}):")
    for m in milestones:
        lines.append(f"  {m['name']!r} -- target {m['target_date']}, status {m['status']}")

    accepted_deliverables = [b for b in backlog_items if b["type"] == "epic" and b.get("accepted_at")]
    lines.append(f"\nAccepted deliverables ({len(accepted_deliverables)}):")
    for b in accepted_deliverables:
        lines.append(f"  {b['title']!r} (accepted {b['accepted_at']})")

    if milestone_change_history:
        lines.append(f"\nMilestone change requests ({len(milestone_change_history)}):")
        for c in milestone_change_history:
            lines.append(f"  {c['milestone_name']!r} ({c['change_type']}, {c['status']}): {c['rationale']!r}")

    return "\n".join(lines)


def _run_tool_loop(llm_client: LLMClient, system_prompt: str, initial_message: str, conn, ctx: RetrospectiveRunContext) -> dict:
    messages = [{"role": "user", "content": initial_message}]
    result = None
    assistant_text = ""
    iteration_limit_reached = False

    for _ in range(MAX_INNER_ITERATIONS):
        result = llm_client.send(system=system_prompt, messages=messages, tools=tools.TOOL_DEFINITIONS)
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


@require_entitlement("retrospective")
def run_project_retrospective(
    conn, org_id: str, project_id: str, entitlement: OrgEntitlement, llm_client: LLMClient | None = None,
) -> dict:
    project = tools.fetch_project_for_retrospective(conn, org_id, project_id)
    if project is None:
        raise ValueError("project not found")
    if project["status"] != "closed":
        raise ValueError(
            f"project must be closed before a retrospective can be generated "
            f"(current status: {project['status']})"
        )

    llm_client = llm_client or default_client()

    status_history = fetch_status_history(conn, project_id)
    risk_history = fetch_risk_history(conn, project_id)
    issue_history = fetch_issue_history(conn, project_id)
    task_update_history = fetch_task_update_history(conn, project_id)
    comms_history = fetch_comms_draft_history(conn, project_id)
    milestones = fetch_milestones(conn, project_id)
    backlog_items = fetch_backlog_items(conn, project_id)
    milestone_change_history = fetch_milestone_change_history(conn, project_id)

    ctx = RetrospectiveRunContext(project_id=project_id, org_id=org_id)
    initial_message = _format_initial_message(
        project["project_name"], status_history, risk_history, issue_history,
        task_update_history, comms_history, milestones, backlog_items, milestone_change_history,
    )
    loop_result = _run_tool_loop(llm_client, RETROSPECTIVE_SYSTEM_PROMPT, initial_message, conn, ctx)

    if not ctx.saved:
        tools.save_fallback_retrospective(conn, ctx)

    return {
        "retrospective_id": ctx.retrospective_id,
        "iteration_limit_reached": loop_result["iteration_limit_reached"],
        "assistant_message": loop_result["assistant_message"],
    }
