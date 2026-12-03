"""Portfolio Agent — single triggered run, org-scoped (no project_id, like Comms Agent). All
rollup math (health, ranking, clustering, conflicts, trend) is computed by plain Python BEFORE the
LLM is ever invoked -- the model's only job is authoring two optional text fields (theme,
reason_summary) layered onto already-fully-computed structure.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from pmo_agents import agent_config
from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.llm_client import LLMClient, build_tool_result_message
from pmo_agents.llm_router import default_client
from pmo_agents.operating_mode import fetch_operating_modes_batch
from pmo_agents.portfolio_agent import (
    aggregation,
    capacity_conflicts,
    cross_project_dependencies,
    materiality,
    resource_conflicts,
    risk_clustering,
    tools,
)
from pmo_agents.budget.tools import fetch_actual_spend_batch, fetch_budget_amounts_batch
from pmo_agents.resources.tools import fetch_active_allocations_by_person
from pmo_agents.source_access import evidence_is_org_readable

MAX_INNER_ITERATIONS = 8

PORTFOLIO_SYSTEM_PROMPT = """You are the Portfolio Agent. A full cross-project rollup has already \
been deterministically computed -- you cannot change project buckets, attention_needed ranking, \
risk group membership/severity, or trend.

Ground rules:
1. Optionally call get_portfolio_context or get_project_detail to see more grounding detail.
2. For risk groups you think deserve a clearer theme than the default, call \
save_portfolio_report with risk_group_themes, referencing each group's exact group_key.
3. For projects you think deserve a sharper reason_summary than the computed reasons list \
already gives, include it in attention_reason_summaries, referencing the exact project_id.
4. Both fields are optional -- the computed reasons/themes are already sufficient without them.
5. Never invent a project, risk, or figure not present in the data shown to you.
6. Each project's operating mode is given below. When drafting that project's reason_summary, \
phrase it advisorily (options/considerations, PM's judgment call) for a "coaching" project, or \
directively as usual for an "autonomous" one -- a risk group's theme spans multiple projects and \
is never varied this way.
7. Call save_portfolio_report exactly once to finish (with or without theme/reason overrides)."""


@dataclass
class PortfolioRunContext:
    org_id: str
    now: object
    project_names: dict
    project_buckets: dict
    portfolio_health: dict
    attention_needed: list
    attention_by_project_id: dict
    risk_groups: list
    risk_groups_by_key: dict
    budget_rollup: dict
    trend: str
    status_batch: dict = field(default_factory=dict)
    risk_batch: dict = field(default_factory=dict)
    issue_batch: dict = field(default_factory=dict)
    saved: bool = False
    portfolio_report_id: str | None = None


def _run_tool_loop(llm_client: LLMClient, system_prompt: str, initial_message: str, conn, ctx: PortfolioRunContext) -> dict:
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


def _format_initial_message(
    portfolio_health: dict, attention_needed: list, risk_groups: list, trend: str,
    project_operating_modes: dict,
) -> str:
    lines = [
        f"Portfolio health (total {portfolio_health['total_projects']} active projects):",
    ]
    for bucket in aggregation.BUCKETS:
        lines.append(f"  {bucket}: {portfolio_health[bucket]['count']}")
    lines.append(f"Trend vs. prior rollup: {trend}")
    lines.append("\nProject operating modes:")
    for pid, mode in project_operating_modes.items():
        lines.append(f"  [{pid}] {mode}")
    lines.append(f"\nAttention needed ({len(attention_needed)} projects, ranked):")
    for a in attention_needed[:10]:
        lines.append(f"- [{a['project_id']}] {a['project_name']}: score={a['score']}, reasons={a['reasons']}")
    lines.append(f"\nTop risk groups ({len(risk_groups)}):")
    for g in risk_groups:
        lines.append(f"- [{g['group_key']}] severity={g['severity']}, projects={g['project_count']}, default_theme={g['theme']!r}")
    return "\n".join(lines)


@require_entitlement("portfolio")
def run_portfolio_rollup(
    conn, org_id: str, entitlement: OrgEntitlement, llm_client: LLMClient | None = None,
    only_if_material: bool = False,
) -> dict:
    """With only_if_material (the background worker), a rollup whose deterministic result matches
    the last saved report is skipped: no LLM call and no new report (see materiality.py for why
    re-saving an unchanged one would be worse than leaving the last one alone)."""
    llm_client = llm_client or default_client()
    now = datetime.now(timezone.utc)
    config = agent_config.get_config(conn, "portfolio", "rubric_thresholds", org_id) or {}
    merged_config = {**aggregation.DEFAULT_THRESHOLDS, **config}

    active_projects = tools.get_active_projects(conn, org_id)
    project_ids = [str(p["id"]) for p in active_projects]
    project_names = {str(p["id"]): p["project_name"] for p in active_projects}

    status_batch = tools.fetch_latest_status_batch(conn, project_ids)
    risk_batch = {
        pid: [
            row for row in rows
            if evidence_is_org_readable(conn, org_id, row.get("evidence"))
        ]
        for pid, rows in tools.fetch_open_risks_batch(conn, project_ids).items()
    }
    issue_batch = {
        pid: [
            row for row in rows
            if evidence_is_org_readable(conn, org_id, row.get("evidence"))
        ]
        for pid, rows in tools.fetch_open_issues_batch(conn, project_ids).items()
    }
    tasks_batch = tools.fetch_tasks_batch(conn, project_ids)

    project_buckets = {}
    project_meta = {}
    for pid in project_ids:
        bucket, meta = aggregation.classify_project_staleness(status_batch.get(pid), now, merged_config)
        project_buckets[pid] = bucket
        project_meta[pid] = meta

    portfolio_health = aggregation.compute_portfolio_health(project_buckets)

    scores_by_project = {
        pid: aggregation.score_project_for_attention(
            project_buckets[pid], project_meta[pid], risk_batch.get(pid, []), merged_config,
            open_issues=issue_batch.get(pid, []),
        )
        for pid in project_ids
    }
    attention_needed = aggregation.rank_attention_needed(scores_by_project, project_names, merged_config)
    attention_by_project_id = {a["project_id"]: a for a in attention_needed}

    rate_config = agent_config.get_config(conn, "budget", "rate_thresholds", org_id) or {}
    hourly_rate = rate_config.get("default_hourly_rate", 100)
    budget_amounts = fetch_budget_amounts_batch(conn, project_ids)
    spend_batch = fetch_actual_spend_batch(conn, project_ids, hourly_rate)
    budget_rollup = aggregation.compute_budget_rollup(spend_batch, budget_amounts, project_names)
    prior_report = tools.fetch_prior_portfolio_report(conn, org_id)
    trend = aggregation.compute_trend(portfolio_health, prior_report, merged_config)

    risk_groups = risk_clustering.cluster_portfolio_risks(risk_batch, project_names, merged_config)
    conflicts = resource_conflicts.detect_shared_resource_conflicts(tasks_batch, project_names, now, merged_config)
    risk_groups.extend(resource_conflicts.resource_conflict_as_risk_group(c) for c in conflicts)

    allocations_by_person = fetch_active_allocations_by_person(conn, org_id, now)
    capacity_issues = capacity_conflicts.detect_capacity_conflicts(allocations_by_person, merged_config)
    risk_groups.extend(capacity_conflicts.capacity_conflict_as_risk_group(c) for c in capacity_issues)

    org_tasks, org_dependencies = cross_project_dependencies.fetch_org_tasks_and_dependencies(conn, project_ids)
    cross_project_issues = cross_project_dependencies.detect_cross_project_dependency_conflicts(
        org_tasks, org_dependencies, project_names, now, merged_config,
    )
    risk_groups.extend(
        cross_project_dependencies.cross_project_dependency_as_risk_group(c) for c in cross_project_issues
    )

    risk_groups.sort(key=lambda g: -risk_clustering.group_score(g))
    risk_groups = risk_groups[: merged_config.get("max_top_risks_groups", 10)]
    risk_groups_by_key = {g["group_key"]: g for g in risk_groups}

    if only_if_material:
        reasons = materiality.material_changes(
            prior_report, portfolio_health, attention_needed, risk_groups, budget_rollup, now,
        )
        if not reasons:
            return {
                "assistant_message": "", "iteration_limit_reached": False, "skipped": "unchanged",
                "portfolio_report_id": str(prior_report["id"]), "portfolio_health": prior_report["portfolio_health"],
                "trend": prior_report["trend"], "attention_needed_count": len(attention_needed),
                "top_risks_count": len(risk_groups),
            }

    ctx = PortfolioRunContext(
        org_id=org_id, now=now, project_names=project_names, project_buckets=project_buckets,
        portfolio_health=portfolio_health, attention_needed=attention_needed,
        attention_by_project_id=attention_by_project_id, risk_groups=risk_groups,
        risk_groups_by_key=risk_groups_by_key, budget_rollup=budget_rollup, trend=trend,
        status_batch=status_batch, risk_batch=risk_batch, issue_batch=issue_batch,
    )

    project_operating_modes = fetch_operating_modes_batch(conn, project_ids)
    initial_message = _format_initial_message(
        portfolio_health, attention_needed, risk_groups, trend, project_operating_modes
    )
    loop_result = _run_tool_loop(llm_client, PORTFOLIO_SYSTEM_PROMPT, initial_message, conn, ctx)

    if not ctx.saved:
        tools.save_fallback_portfolio_report(conn, ctx)

    return {
        "assistant_message": loop_result["assistant_message"],
        "iteration_limit_reached": loop_result["iteration_limit_reached"],
        "portfolio_report_id": ctx.portfolio_report_id,
        "portfolio_health": ctx.portfolio_health,
        "trend": ctx.trend,
        "attention_needed_count": len(ctx.attention_needed),
        "top_risks_count": len(ctx.risk_groups),
    }
