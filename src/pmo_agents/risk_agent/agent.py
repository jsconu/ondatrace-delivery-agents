"""Risk Agent — single triggered run, no session (like Backlog/BA and Status). All risk detection
is computed by plain Python BEFORE the LLM is ever invoked -- the model's only job is grounding a
non-binding suggested_action for each already-detected candidate, never inventing or renaming one.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

from pmo_agents import agent_config, memory
from pmo_agents.agent_contract import apply_agent_contract
from pmo_agents.entitlements import OrgEntitlement, require_entitlement
from pmo_agents.llm_client import LLMClient, build_tool_result_message
from pmo_agents.llm_router import default_client
from pmo_agents.operating_mode import apply_coaching_guidance, fetch_operating_mode
from pmo_agents.risk_agent import rubric, tools
from pmo_agents.status_agent.tools import fetch_prior_status, fetch_task_updates_by_task

MAX_INNER_ITERATIONS = 8

RISK_SYSTEM_PROMPT = """You are the Risk Agent. A set of risk candidates (things that might \
happen) and issue candidates (things that have already happened) has already been \
deterministically detected for this project -- you cannot invent a new one, rename one, or \
change its severity/category/evidence.

Ground rules:
1. Optionally call get_dependency_graph, get_status_context, or scan_comms_for_risk_language to \
see more context for grounding your suggested actions.
2. Call get_known_risks if you want to see what the stakeholder has already accepted.
3. For each candidate you think is worth a suggested action, call upsert_risk with its exact \
risk_key and a short, concrete, non-binding suggested_action grounded in the evidence shown to \
you -- never invent specifics not present in that evidence. Consider the real range of response \
strategies -- avoid (change the plan to eliminate the risk entirely), mitigate (reduce its \
likelihood/impact), transfer (shift it to whoever is better positioned -- a vendor, a contract \
term), or accept (a deliberate, stated decision to live with it) -- rather than defaulting to \
"mitigate" by reflex; per real PM practice, avoid is the option teams reach for too rarely.
4. You do not have to call upsert_risk for every candidate -- any candidate you don't touch is \
still recorded automatically with no suggested_action.
5. If something concerning appears that none of the candidates capture, call \
flag_for_orchestrator with a reason.
6. When done, respond with a short plain-text summary and stop calling tools."""


@dataclass
class RiskRunContext:
    project_id: str
    org_id: str
    now: object
    tasks: list
    dependencies: list
    risk_candidates_by_key: dict
    issue_candidates_by_key: dict
    known_risks: list
    status_context: dict | None
    charter: dict
    suppressed_known_risks: list = field(default_factory=list)
    written_keys: set = field(default_factory=set)


def _format_candidate_group(label: str, candidates: dict) -> list[str]:
    if not candidates:
        return [f"No {label} candidates detected this run."]
    lines = [f"{label.capitalize()} candidates:"]
    lines.extend(
        f"- [{key}] ({c['category']}/{c['severity']}"
        f"{', customer-facing' if c.get('customer_facing') else ''}) {c['risk_description']}"
        for key, c in candidates.items()
    )
    return lines


def _format_candidates(risk_candidates: dict, issue_candidates: dict) -> str:
    lines = _format_candidate_group("risk", risk_candidates)
    lines.append("")
    lines.extend(_format_candidate_group("issue", issue_candidates))
    return "\n".join(lines)


def _run_tool_loop(llm_client: LLMClient, system_prompt: str, initial_message: str, conn, ctx: RiskRunContext) -> dict:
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


@require_entitlement("risk")
def run_risk_scan(
    conn, org_id: str, project_id: str, entitlement: OrgEntitlement, llm_client: LLMClient | None = None,
    milestone_proximity_days: int | None = None, only_if_new: bool = False,
) -> dict:
    """With only_if_new (the background worker), detection and the deterministic upsert and
    close-stale steps still run in full (they are free), but the LLM, which only writes each
    candidate's suggested_action, is consulted only for candidates that are new, reopened, or
    changed severity since the last scan. Findings already written keep their suggested_action."""
    llm_client = llm_client or default_client()
    now = datetime.now(timezone.utc)
    config = agent_config.get_config(conn, "risk", "rubric_thresholds", org_id) or {}

    project_tasks = tools.fetch_tasks(conn, project_id)
    dependencies = tools.fetch_dependencies(conn, project_id)
    task_updates_by_task = fetch_task_updates_by_task(conn, project_id)
    status_context = fetch_prior_status(conn, project_id)
    charter = tools.fetch_charter(conn, project_id)
    comms = tools.fetch_comms(conn, project_id)

    # Risk candidates: things that MIGHT happen -- genuine leading indicators.
    all_risk_candidates: dict = {}
    all_risk_candidates.update(rubric.detect_slack_erosion_risks(project_tasks, dependencies, now, config))
    all_risk_candidates.update(
        rubric.detect_scope_creep_risk(project_tasks, charter.get("scope_in") or [], now, project_id, config)
    )

    # Issue candidates: things that have ALREADY happened (PM-interview-calibrated, 2026-09-01:
    # "risk = a maybe; issue = already happened" -- these get their own table/workflow, not folded
    # into risk_register even with clear labeling). The detector functions themselves are
    # unchanged -- only which dict their output lands in, and which table it's persisted to.
    all_issue_candidates: dict = {}
    all_issue_candidates.update(rubric.detect_dependency_chain_risks(project_tasks, dependencies, now, config))
    if status_context is not None:
        all_issue_candidates.update(rubric.detect_ownerless_risks(status_context["blockers"], now, config))
    else:
        # Raw-task-data-only fallback (doc 10) -- Risk entitled without Status, or this project
        # simply has no status_reports row yet. Task-level ownerless detection only; milestone
        # ownerlessness stays uncovered until Status actually runs (see rubric.py's docstring).
        first_detected_dates = tools.fetch_first_detected_dates(conn, project_id)
        all_issue_candidates.update(
            rubric.detect_ownerless_tasks_fallback(project_tasks, first_detected_dates, now, config)
        )
    all_issue_candidates.update(rubric.detect_technical_debt_by_task(project_tasks, task_updates_by_task, config))
    all_issue_candidates.update(rubric.detect_technical_debt_from_comms(comms, project_tasks, project_id, config))
    all_issue_candidates.update(rubric.detect_reopened_work_risks(project_tasks, config))

    rubric.apply_milestone_proximity_tightening(all_risk_candidates, milestone_proximity_days, config)
    rubric.apply_milestone_proximity_tightening(all_issue_candidates, milestone_proximity_days, config)

    tasks_by_id = {str(t["id"]): t for t in project_tasks}
    for candidate in list(all_risk_candidates.values()) + list(all_issue_candidates.values()):
        candidate["customer_facing"] = rubric.customer_facing_from_evidence(candidate["evidence"], tasks_by_id)

    known_risks = charter.get("known_risks") or []

    existing_risk_keys = tools.fetch_existing_risk_keys(conn, project_id)
    new_risk_candidates = {k: v for k, v in all_risk_candidates.items() if k not in existing_risk_keys}
    kept_new_risks, suppressed_risks = rubric.dedupe_against_known_risks(new_risk_candidates, known_risks, config)
    final_risk_candidates = {
        **{k: v for k, v in all_risk_candidates.items() if k in existing_risk_keys}, **kept_new_risks,
    }

    existing_issue_keys = tools.fetch_existing_issue_keys(conn, project_id)
    new_issue_candidates = {k: v for k, v in all_issue_candidates.items() if k not in existing_issue_keys}
    kept_new_issues, suppressed_issues = rubric.dedupe_against_known_risks(new_issue_candidates, known_risks, config)
    final_issue_candidates = {
        **{k: v for k, v in all_issue_candidates.items() if k in existing_issue_keys}, **kept_new_issues,
    }

    suppressed = suppressed_risks + suppressed_issues

    ctx = RiskRunContext(
        project_id=project_id, org_id=org_id, now=now, tasks=project_tasks, dependencies=dependencies,
        risk_candidates_by_key=final_risk_candidates, issue_candidates_by_key=final_issue_candidates,
        known_risks=known_risks, status_context=status_context, charter=charter,
        suppressed_known_risks=suppressed,
    )

    to_review_risks, to_review_issues = final_risk_candidates, final_issue_candidates
    if only_if_new:
        open_severities = tools.fetch_open_severities(conn, project_id)

        def _needs_review(candidates: dict) -> dict:
            return {
                k: v for k, v in candidates.items()
                if k not in open_severities or open_severities[k] != v["severity"]
            }

        to_review_risks, to_review_issues = _needs_review(final_risk_candidates), _needs_review(final_issue_candidates)

    if only_if_new and not to_review_risks and not to_review_issues:
        loop_result = {"assistant_message": "", "iteration_limit_reached": False}
    else:
        # Approved lessons/facts from this org's earlier projects, matched on this project's name and
        # scope -- recalled only here, when the model actually runs, so recall_count reflects real use.
        recall_query = " ".join([charter.get("project_name") or "", *(str(s) for s in charter.get("scope_in") or [])])
        memories = memory.recall(
            conn, org_id, project_id=project_id, query=recall_query, kinds=("lesson", "fact"), limit=5,
        )
        initial_message = (
            "This run detected the following risk and issue candidates:\n"
            + _format_candidates(to_review_risks, to_review_issues)
            + memory.format_for_prompt(memories)
        )
        system_prompt = apply_coaching_guidance(
            apply_agent_contract(RISK_SYSTEM_PROMPT), fetch_operating_mode(conn, project_id)
        )
        loop_result = _run_tool_loop(llm_client, system_prompt, initial_message, conn, ctx)

    for risk_key, candidate in ctx.risk_candidates_by_key.items():
        if risk_key not in ctx.written_keys:
            tools.upsert_risk_from_candidate(conn, project_id, risk_key, candidate, suggested_action=None)
    for issue_key, candidate in ctx.issue_candidates_by_key.items():
        if issue_key not in ctx.written_keys:
            tools.upsert_issue_from_candidate(conn, project_id, issue_key, candidate, suggested_action=None)

    closed_count = tools.close_stale_risks(conn, project_id, set(all_risk_candidates.keys()))
    closed_issue_count = tools.close_stale_issues(conn, project_id, set(all_issue_candidates.keys()))

    return {
        "assistant_message": loop_result["assistant_message"],
        "iteration_limit_reached": loop_result["iteration_limit_reached"],
        "risk_count": len(final_risk_candidates),
        "issue_count": len(final_issue_candidates),
        "closed_count": closed_count,
        "closed_issue_count": closed_issue_count,
        "suppressed_known_risks": suppressed,
    }
