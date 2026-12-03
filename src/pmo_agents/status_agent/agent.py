"""Status Agent — single triggered run, no session (like Backlog/BA, unlike Intake). All
rubric-driven output (overall_status, confidence, blockers, stale_items, milestone changes,
accomplishments) is computed by plain Python BEFORE the LLM is ever invoked -- the model's only
job is narrative_summary synthesis on top of the already-decided classification.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from pmo_agents import agent_config
from pmo_agents.agent_contract import apply_agent_contract
from pmo_agents.budget.tools import fetch_actual_spend, fetch_budget_amounts_batch
from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.metrics.tools import fetch_metrics_with_latest_values
from pmo_agents.llm_client import LLMClient, build_tool_result_message
from pmo_agents.llm_router import default_client
from pmo_agents.operating_mode import apply_coaching_guidance, fetch_operating_mode
from pmo_agents.status_agent import changes, materiality, rubric, tools

MAX_INNER_ITERATIONS = 6

STATUS_SYSTEM_PROMPT = """You are the Status Agent. A deterministic rubric has already classified \
this project's status -- you cannot change that classification. Your job is only to:

1. Optionally call get_comms_since to see recent messages/notes for qualitative context.
2. Write a 2-4 sentence narrative_summary synthesizing the situation honestly, grounded in the \
already-computed status_citations, blockers, and accomplishments shown to you -- don't invent \
specifics not present in that data.
3. If comms reveal a qualitative accomplishment not tied to a specific task/milestone (e.g. a \
stakeholder sign-off mentioned only in a message), include it via \
additional_accomplishments when you call save_status_report.
4. Call save_status_report exactly once to finish.
5. If something concerning appears in comms that the rubric wouldn't catch, you may also call \
flag_for_orchestrator with a reason -- this is separate from the automatic off_track escalation \
that already happens regardless of what you do.

Never state a different overall_status than the one already computed. Never omit a blocker or \
stale item that's shown to you."""


@dataclass
class StatusRunContext:
    project_id: str
    org_id: str
    now: object
    rubric_result: rubric.RubricResult
    changes_result: changes.ChangesResult
    prior_report: dict | None
    charter: dict
    saved: bool = False
    status_report_id: str | None = None


def _format_status_context(ctx: StatusRunContext) -> str:
    lines = [
        f"Computed overall_status: {ctx.rubric_result.overall_status} (confidence: {ctx.rubric_result.confidence})",
        f"Citations: {'; '.join(ctx.rubric_result.status_citations) or 'none'}",
        f"Blockers: {len(ctx.changes_result.blockers)}",
        f"Stale items: {len(ctx.rubric_result.stale_items)}",
        f"Accomplishments since last report: {len(ctx.changes_result.accomplishments)}",
    ]
    return "\n".join(lines)


def _run_tool_loop(llm_client: LLMClient, system_prompt: str, initial_message: str, conn, ctx: StatusRunContext) -> dict:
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


def _heartbeat_days(conn, org_id: str) -> int:
    """Derived from the same setting Portfolio uses to call a project stale, so the two cannot drift."""
    from pmo_agents.portfolio_agent.aggregation import DEFAULT_THRESHOLDS as PORTFOLIO_DEFAULTS

    portfolio_config = agent_config.get_config(conn, "portfolio", "rubric_thresholds", org_id) or {}
    staleness = portfolio_config.get("status_staleness_days", PORTFOLIO_DEFAULTS["status_staleness_days"])
    return materiality.heartbeat_days(staleness)


@require_entitlement("status")
def run_status_check(
    conn, org_id: str, project_id: str, entitlement: OrgEntitlement, llm_client: LLMClient | None = None,
    only_if_material: bool = False,
) -> dict:
    """With only_if_material (the background worker), a project whose fresh deterministic result
    matches its last saved report is skipped: no LLM call, no new report, and the result is the
    saved report's own, so callers see the same shape either way. A report is still saved at least
    every few days (see materiality.heartbeat_days), because Portfolio reads a silent project as
    abandoned."""
    llm_client = llm_client or default_client()
    # timezone-aware to match the tz-aware datetimes Postgres returns for timestamptz columns --
    # a naive datetime.now() here would crash comparisons against fetched task/report timestamps.
    now = datetime.now(timezone.utc)

    config = agent_config.get_config(conn, "status", "rubric_thresholds", org_id) or {}

    tasks = tools.fetch_tasks(conn, project_id)
    milestones = tools.fetch_milestones(conn, project_id)
    task_updates_by_task = tools.fetch_task_updates_by_task(conn, project_id)
    prior_report = tools.fetch_prior_status(conn, project_id)
    charter = tools.fetch_charter(conn, project_id)

    changes_result = changes.compute_changes(tasks, milestones, prior_report, now, config)

    budget_signal = None
    budget_amount = fetch_budget_amounts_batch(conn, [project_id]).get(project_id)
    if budget_amount is not None:
        rate_config = agent_config.get_config(conn, "budget", "rate_thresholds", org_id) or {}
        hourly_rate = rate_config.get("default_hourly_rate", 100)
        spend = fetch_actual_spend(conn, project_id, hourly_rate)
        budget_signal = {
            "budget_amount": budget_amount,
            "total_spend": spend["total_spend"],
            "overrun_pct": ((spend["total_spend"] - budget_amount) / budget_amount * 100) if budget_amount else None,
        }

    metric_signals = []
    for m in fetch_metrics_with_latest_values(conn, project_id):
        if m["target_value"] is None or m["direction"] is None or m["latest_value"] is None:
            continue  # skip entirely, never guess -- matches budget_signal's own discipline
        target = float(m["target_value"])
        if target == 0:
            continue
        latest = float(m["latest_value"])
        if m["direction"] == "higher_is_better":
            shortfall_pct = ((target - latest) / target) * 100
        else:
            shortfall_pct = ((latest - target) / target) * 100
        metric_signals.append({
            "metric_name": m["name"], "target_value": target, "latest_value": latest,
            "direction": m["direction"], "shortfall_pct": shortfall_pct,
        })

    rubric_result = rubric.classify_status(
        tasks, milestones, task_updates_by_task, changes_result.blockers, now, config,
        budget_signal=budget_signal, metric_signals=metric_signals,
    )

    if only_if_material:
        reasons = materiality.material_changes(
            prior_report, rubric_result, changes_result, now, _heartbeat_days(conn, org_id),
        )
        if not reasons:
            return {
                "assistant_message": "", "iteration_limit_reached": False,
                "overall_status": prior_report["overall_status"], "confidence": prior_report["confidence"],
                "status_citations": prior_report["status_citations"],
                "status_report_id": str(prior_report["id"]), "skipped": "unchanged",
            }

    ctx = StatusRunContext(
        project_id=project_id, org_id=org_id, now=now, rubric_result=rubric_result,
        changes_result=changes_result, prior_report=prior_report, charter=charter,
    )

    initial_message = "Here is this run's already-computed status context:\n" + _format_status_context(ctx)
    system_prompt = apply_coaching_guidance(
        apply_agent_contract(STATUS_SYSTEM_PROMPT), fetch_operating_mode(conn, project_id)
    )
    loop_result = _run_tool_loop(llm_client, system_prompt, initial_message, conn, ctx)

    if not ctx.saved:
        narrative = changes.fallback_narrative(
            rubric_result.overall_status, changes_result.blockers, changes_result.accomplishments,
            rubric_result.stale_items,
        )
        tools.save_fallback_report(conn, ctx, narrative)

    was_off_track_before = bool(prior_report and prior_report.get("overall_status") == "off_track")
    if rubric_result.overall_status == "off_track" and not was_off_track_before:
        tools.log_orchestrator_escalation(
            conn, org_id, project_id, "Project newly classified off_track", auto=True,
        )

    return {
        "assistant_message": loop_result["assistant_message"],
        "iteration_limit_reached": loop_result["iteration_limit_reached"],
        "overall_status": rubric_result.overall_status,
        "confidence": rubric_result.confidence,
        "status_citations": rubric_result.status_citations,
        "status_report_id": ctx.status_report_id,
    }
