"""Digest Agent -- generates a point-in-time daily/weekly/monthly progress digest for an org,
aggregating status/risk/issue/task-update changes since the last digest of the same period type.
Distinct from Portfolio Agent's always-current dashboard rollup (see Phase 31's Context: a digest
is read once, archived, delivered on a cadence -- a genuinely different consumption pattern).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from pmo_agents.digest import tools
from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.llm_client import LLMClient, build_tool_result_message
from pmo_agents.llm_router import default_client
from pmo_agents.notifications.email import default_email_sender
from pmo_agents.notifications.tools import list_org_member_emails
from pmo_agents.orchestrator_agent.tools import fetch_nearest_upcoming_milestone_days
from pmo_agents.portfolio_agent.tools import fetch_latest_status_batch, get_active_projects
from pmo_agents.task_update_agent.tools import fetch_task_update_history_batch

MAX_INNER_ITERATIONS = 6
VALID_PERIOD_TYPES = ("daily", "weekly", "monthly")

DIGEST_SYSTEM_PROMPT = """You are the Digest Agent. You've been shown a period-bounded summary of \
changes across an org's active projects -- status snapshots, newly detected or resolved issues, \
newly detected risks, applied/approved task updates, and how soon each project's nearest milestone \
is due.

Ground rules:
1. Write a concise, readable narrative organized by project, highlighting what actually changed \
this period -- never invent a figure, date, or name not present in the data shown to you.
2. If nothing meaningful changed for a project, say so briefly rather than padding with filler.
3. Call save_digest exactly once with a short title and the narrative body, then stop."""


@dataclass
class DigestRunContext:
    org_id: str
    period_type: str
    period_start: object
    period_end: object
    saved: bool = False
    notification_id: str | None = None
    notification_title: str | None = None
    notification_body: str | None = None


def _format_initial_message(
    period_type: str, period_start, period_end, project_names: dict, status_batch: dict,
    new_risks_batch: dict, new_or_resolved_issues_batch: dict, task_update_batch: dict,
    milestone_proximity: dict, status_changes: dict | None = None,
) -> str:
    lines = [
        f"{period_type.capitalize()} digest for {period_start} to {period_end}. "
        f"Active projects: {len(project_names)}."
    ]
    if not project_names:
        lines.append("No active projects in this org.")
        return "\n".join(lines)

    for pid, name in project_names.items():
        lines.append(f"\n[{pid}] {name}:")
        status = status_batch.get(pid)
        change = (status_changes or {}).get(pid)
        if change:
            lines.append(f"  Status changed this period: {change['previous'] or 'no earlier report'} -> {change['current']}")
        if status:
            lines.append(f"  Status: {status['overall_status']} -- {status['narrative_summary']!r}")
        else:
            lines.append("  Status: no status report on file.")
        for r in new_risks_batch.get(pid, []):
            lines.append(f"  New risk (severity={r['severity']}): {r['risk_description']!r}")
        for i in new_or_resolved_issues_batch.get(pid, []):
            lines.append(f"  Issue [{i['status']}] (severity={i['severity']}): {i['issue_description']!r}")
        for u in task_update_batch.get(pid, []):
            lines.append(
                f"  Task update: {u['task_title']!r} {u['field']} "
                f"{u['previous_value']} -> {u['new_value']} ({u['status']})"
            )
        days = milestone_proximity.get(pid)
        if days is not None:
            lines.append(f"  Nearest upcoming milestone: {days} day(s) away.")
    return "\n".join(lines)


def _run_tool_loop(llm_client: LLMClient, system_prompt: str, initial_message: str, conn, ctx: DigestRunContext) -> dict:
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


@require_entitlement("digest")
def run_digest_generation(
    conn, org_id: str, period_type: str, entitlement: OrgEntitlement, llm_client: LLMClient | None = None,
    email_sender=None, only_if_changed: bool = False,
) -> dict:
    """CLI-invoked entry point, not a FastAPI route -- email_sender follows the same plain-
    argument-with-a-real-default shape llm_client already uses (see below), not a Depends() chain.

    With only_if_changed (the background worker), a period with nothing in it (no status change, new
    risk, issue change or task update) is skipped: no LLM call, no digest and no email. Nothing is
    saved, so the next digest of this type still starts from the last one and covers the gap."""
    if period_type not in VALID_PERIOD_TYPES:
        raise ValueError(f"invalid period_type: {period_type!r}, must be one of {VALID_PERIOD_TYPES}")

    llm_client = llm_client or default_client()
    email_sender = email_sender or default_email_sender()
    now = datetime.now(timezone.utc)

    last_digest = tools.fetch_last_digest(conn, org_id, period_type)
    period_start, period_end = tools.compute_period(period_type, last_digest, now)

    projects = get_active_projects(conn, org_id)
    project_ids = [str(p["id"]) for p in projects]
    project_names = {str(p["id"]): p["project_name"] for p in projects}

    status_batch = fetch_latest_status_batch(conn, project_ids)
    new_risks_batch = tools.fetch_new_risks_batch(conn, project_ids, period_start)
    new_or_resolved_issues_batch = tools.fetch_new_or_resolved_issues_batch(conn, project_ids, period_start)
    task_update_batch = fetch_task_update_history_batch(conn, project_ids, period_start)
    milestone_proximity = {
        pid: fetch_nearest_upcoming_milestone_days(conn, pid, now, {}) for pid in project_ids
    }

    status_changes = tools.fetch_status_changes_batch(conn, project_ids, period_start)
    if only_if_changed and not tools.has_content(
        status_changes, new_risks_batch, new_or_resolved_issues_batch, task_update_batch,
    ):
        return {
            "notification_id": None, "iteration_limit_reached": False, "assistant_message": "",
            "skipped": "nothing_changed",
        }

    ctx = DigestRunContext(
        org_id=org_id, period_type=period_type, period_start=period_start, period_end=period_end,
    )

    initial_message = _format_initial_message(
        period_type, period_start, period_end, project_names, status_batch, new_risks_batch,
        new_or_resolved_issues_batch, task_update_batch, milestone_proximity, status_changes,
    )
    loop_result = _run_tool_loop(llm_client, DIGEST_SYSTEM_PROMPT, initial_message, conn, ctx)

    if not ctx.saved:
        tools.save_fallback_digest(
            conn, ctx, project_names, status_batch, new_risks_batch,
            new_or_resolved_issues_batch, task_update_batch,
        )

    if ctx.saved:
        email_sender.send(list_org_member_emails(conn, org_id), ctx.notification_title, ctx.notification_body)

    return {
        "notification_id": ctx.notification_id,
        "iteration_limit_reached": loop_result["iteration_limit_reached"],
        "assistant_message": loop_result["assistant_message"],
    }
