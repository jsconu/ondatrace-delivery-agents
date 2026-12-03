"""Task Update Agent — single triggered run, project-scoped (like Risk/Status). Reviews each
native task's recent task_updates/comms_log evidence in one bounded tool-use loop and proposes
field changes it can ground in that evidence; whether a proposal applies immediately or queues for
human approval is decided by deterministic action policy (including operating mode and
customer-facing impact), never by the model. Connector-synced tasks are never shown or targetable
(Phase 30 Context decision 3).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from pmo_agents.agent_contract import apply_agent_contract
from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.llm_client import LLMClient, build_tool_result_message
from pmo_agents.llm_router import default_client
from pmo_agents.operating_mode import fetch_operating_mode
from pmo_agents.risk_agent.tools import fetch_comms
from pmo_agents.status_agent.tools import fetch_task_updates_by_task
from pmo_agents.task_update_agent import tools

MAX_INNER_ITERATIONS = 10

TASK_UPDATE_SYSTEM_PROMPT = """You are the Task Update Agent. You've been shown a set of tasks \
along with their recent update history and any comms mentioning them. For each task, decide \
whether the evidence clearly implies a specific field should change (status, owner, due_date, or \
planned_start_date).

Ground rules:
1. Only call suggest_task_update when the evidence is a clear, specific statement about that \
exact task -- never infer from vague or unrelated text.
2. Never invent a date or name not actually present in the evidence shown to you.
3. When proposing a status change, use ONLY one of these exact values: not_started, in_progress, \
blocked, done, cancelled -- never a synonym like "completed" or "finished", since other parts of \
this system match status by exact string.
4. A task with no clear signal should simply be left alone -- most tasks in most runs need nothing.
5. Ground your rationale in the specific evidence text that justifies the change.
6. When done reviewing every task, respond with a short plain-text summary and stop calling tools."""


@dataclass
class TaskUpdateRunContext:
    project_id: str
    org_id: str
    operating_mode: str
    native_tasks_by_id: dict
    applied_count: int = 0
    suggested_count: int = 0


def _format_evidence(task: dict, updates: list[dict], comms: list[dict]) -> str:
    lines = [
        f"Task [{task['id']}] {task['title']!r} -- status={task['status']}, owner={task['owner']}, "
        f"due_date={task['due_date']}, planned_start_date={task['planned_start_date']}"
    ]
    if updates:
        lines.append("  Recent task updates:")
        for u in updates:
            lines.append(f"    - ({u['created_at']}) {u['update_text']!r}")
    if comms:
        lines.append("  Comms mentioning this task:")
        for c in comms:
            lines.append(f"    - ({c['created_at']}) {c['body']!r}")
    if not updates and not comms:
        lines.append("  No recent update history or comms mentions.")
    return "\n".join(lines)


def _format_initial_message(native_tasks: list[dict], task_updates_by_task: dict, comms: list[dict]) -> str:
    if not native_tasks:
        return "No native (non-connector-synced) tasks exist for this project."
    lines = [f"{len(native_tasks)} native task(s) to review:"]
    for task in native_tasks:
        task_id = str(task["id"])
        updates = task_updates_by_task.get(task_id, [])
        title = task.get("title") or ""
        matched_comms = [c for c in comms if title and title.lower() in (c.get("body") or "").lower()]
        lines.append(_format_evidence(task, updates, matched_comms))
    return "\n".join(lines)


def _run_tool_loop(
    llm_client: LLMClient, system_prompt: str, initial_message: str, conn, ctx: TaskUpdateRunContext
) -> dict:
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


@require_entitlement("task_updates")
def run_task_update_scan(
    conn, org_id: str, project_id: str, entitlement: OrgEntitlement, llm_client: LLMClient | None = None,
    only_evidence_since: datetime | None = None,
) -> dict:
    """With only_evidence_since (the background worker, passing its last successful run), a project
    with no task update and no comms newer than that is skipped without an LLM call. Otherwise the
    whole project is reviewed in one conversation, exactly as a manual run does."""
    llm_client = llm_client or default_client()
    operating_mode = fetch_operating_mode(conn, project_id)

    native_tasks = tools.fetch_native_tasks(conn, project_id)
    task_updates_by_task = fetch_task_updates_by_task(conn, project_id)
    comms = fetch_comms(conn, project_id)

    if only_evidence_since is not None:
        has_new_evidence = bool(fetch_comms(conn, project_id, since=only_evidence_since)) or any(
            u["created_at"] > only_evidence_since for updates in task_updates_by_task.values() for u in updates
        )
        if not has_new_evidence:
            return {
                "applied_count": 0, "suggested_count": 0, "iteration_limit_reached": False,
                "assistant_message": "", "skipped": "no_new_evidence",
            }

    ctx = TaskUpdateRunContext(
        project_id=project_id, org_id=org_id, operating_mode=operating_mode,
        native_tasks_by_id={str(t["id"]): t for t in native_tasks},
    )

    if not native_tasks:
        return {
            "applied_count": 0, "suggested_count": 0, "iteration_limit_reached": False,
            "assistant_message": "No native tasks to review this run.",
        }

    initial_message = _format_initial_message(native_tasks, task_updates_by_task, comms)
    loop_result = _run_tool_loop(
        llm_client, apply_agent_contract(TASK_UPDATE_SYSTEM_PROMPT), initial_message, conn, ctx
    )

    return {
        "applied_count": ctx.applied_count,
        "suggested_count": ctx.suggested_count,
        "iteration_limit_reached": loop_result["iteration_limit_reached"],
        "assistant_message": loop_result["assistant_message"],
    }
