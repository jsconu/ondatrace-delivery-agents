"""Orchestrator Agent -- routes triggers to the right specialist(s), sequences multi-agent
workflows, resolves conflicts between two specialists' conclusions about the same project, and
handles escalations. Unlike every other agent in this suite, Orchestrator makes zero LLM calls of
its own (see routing.py's module docstring for why) -- the `llm_client` parameter on every workflow
entry point below is pure pass-through plumbing to the specialists that actually need it.

Orchestrator's own entry points are never wrapped in @require_entitlement("orchestrator") -- per
doc 10, it ships free with any bundle; only its *dispatches* to specialists are entitlement-gated,
via dispatch_specialist below.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

import sentry_sdk

from pmo_agents import agent_config
from pmo_agents.llm_usage import AIUsageLimitError
from pmo_agents.pilot_scope import paused
from pmo_agents.comms_agent.agent import run_comms_draft
from pmo_agents.comms_agent.tools import fetch_highest_project_influence_level
from pmo_agents.entitlements import EntitlementError, check_entitlement
from pmo_agents.intake.agent import run_intake_turn
from pmo_agents.notifications import tools as notifications_tools
from pmo_agents.notifications.email import default_email_sender
from pmo_agents.orchestrator_agent import routing, tools
from pmo_agents.portfolio_agent.agent import run_portfolio_rollup
from pmo_agents.portfolio_agent.tools import fetch_prior_portfolio_report, get_active_projects
from pmo_agents.risk_agent.agent import run_risk_scan
from pmo_agents.status_agent.agent import run_status_check
from pmo_agents.status_agent.tools import fetch_prior_status
from pmo_agents.task_update_agent.agent import run_task_update_scan


def dispatch_specialist(
    conn, org_id: str, agent_name: str, fn, *args,
    event_type: str, context: dict | None = None, **kwargs,
) -> dict:
    """Entitlement-gated, failure-tolerant wrapper around a specialist's real entry point.

    Checks entitlement FIRST (rather than relying solely on the specialist's own
    @require_entitlement decorator raising) so a missing entitlement produces a clean, early
    "skipped" outcome before wasting a DB/LLM round-trip on a call that would fail anyway, and
    reads as an intentional routing decision rather than an incidental caught exception.

    Any OTHER exception from the specialist call is caught into a "failed" decision -- this is the
    exact mechanism that makes the partial-pipeline-failure acceptance criterion true: one
    project's Status Agent raising can never abort the whole scheduled-cycle loop. Every branch
    (skip/fail/success) always calls log_decision, so orchestration_log has a complete record.
    """
    context = context or {}
    try:
        check_entitlement(conn, org_id, agent_name)
    except EntitlementError as exc:
        decision = {**context, "agent_name": agent_name, "outcome": "skipped_not_entitled", "detail": str(exc)}
        tools.log_decision(conn, org_id, event_type, decision)
        return {"outcome": "skipped_not_entitled", "agent_name": agent_name, "detail": str(exc), "data": None}

    try:
        # A savepoint: if the specialist fails with a database error the transaction would
        # otherwise be unusable, so the failure below could not even be logged, and every later
        # step (for every later project) sharing this connection would fail with it.
        with conn.transaction():
            data = fn(conn, org_id, *args, **kwargs)
    except AIUsageLimitError as exc:
        decision = {**context, "agent_name": agent_name, "outcome": "skipped_ai_limit", "detail": str(exc)}
        tools.log_decision(conn, org_id, event_type, decision)
        return {"outcome": "skipped_ai_limit", "agent_name": agent_name, "detail": str(exc), "data": None}
    except Exception as exc:
        # Caught on purpose, which also means nothing reaches Sentry's uncaught-exception hook:
        # report it explicitly, or an unattended agent failure is invisible.
        with sentry_sdk.new_scope() as scope:
            scope.set_tag("agent", agent_name)
            scope.set_tag("org_id", org_id)
            if context.get("project_id"):
                scope.set_tag("project_id", context["project_id"])
            sentry_sdk.capture_exception(exc)
        decision = {**context, "agent_name": agent_name, "outcome": "failed", "detail": str(exc)}
        tools.log_decision(conn, org_id, event_type, decision)
        return {"outcome": "failed", "agent_name": agent_name, "detail": str(exc), "data": None}

    tools.log_decision(conn, org_id, event_type, {**context, "agent_name": agent_name, "outcome": "dispatched"})
    return {"outcome": "dispatched", "agent_name": agent_name, "detail": None, "data": data}


def _should_dispatch_comms(
    status_data: dict | None, conflict: dict | None, config: dict, new_risk_refs: list[dict] | None = None,
) -> tuple[bool, str | None]:
    """Config-driven, not hardcoded conditionals -- honors "routing rules live in config" for this
    decision too, not just classify_trigger/resolve_conflict. A detected conflict always escalates,
    since it means Risk surfaced something Status's own classification didn't reflect.

    When Status didn't run this cycle (status_data is None -- not entitled, or any other dispatch
    failure), there is no classification to reconcile against, and conflict is always None in that
    case (run_scheduled_cycle never calls resolve_conflict without status_data) -- so the decision
    is based purely on whether Risk surfaced any NEW high/critical-severity risk this cycle
    (new_risk_refs is the same before/after diff already computed for conflict resolution in the
    with-status path). This mirrors the with-status rule that a detected conflict always escalates:
    a first-time high/critical risk with nothing to reconcile against is exactly the kind of thing
    that should reach a stakeholder regardless of whether Status Agent is available."""
    if status_data is None:
        return (True, "escalation") if new_risk_refs else (False, None)

    escalation_statuses = set(config.get("comms_escalation_statuses", ["off_track"]))
    trigger_statuses = set(config.get("comms_trigger_statuses", ["off_track", "at_risk"]))
    effective_status = conflict["resolved_status"] if conflict else status_data["overall_status"]

    if conflict and conflict["conflict_detected"]:
        return True, "escalation"
    if effective_status in escalation_statuses:
        return True, "escalation"
    if effective_status in trigger_statuses:
        return True, "internal_team"
    return False, None


DEFAULT_CADENCE_DAYS_BY_INFLUENCE = {"high": 3, "medium": 7, "low": 14}


def _is_comms_cadence_due(last_draft_at, influence_level: str, now, config: dict) -> bool:
    """PM-interview-calibrated (2026-09-02): communication cadence should track a stakeholder's
    actual influence, not just event triggers. Checked only when no event already triggered a
    draft this cycle (see run_scheduled_cycle's else branch below), so cadence never causes a
    second draft in the same cycle as an escalation/at_risk one. No prior draft ever for this
    project -> always due, the same "no baseline yet" instinct as
    portfolio_agent.aggregation.compute_trend's own "baseline" case."""
    cadence_days = config.get("comms_cadence_days_by_influence", DEFAULT_CADENCE_DAYS_BY_INFLUENCE).get(influence_level)
    if cadence_days is None:
        return False
    if last_draft_at is None:
        return True
    return (now - last_draft_at).days >= cadence_days


_STATUS_RANK = {"on_track": 0, "insufficient_data": 1, "at_risk": 2, "off_track": 3}


@dataclass(frozen=True)
class CycleGate:
    """Present only when the background worker runs a project. It turns on change-gating in every
    step, so a project that has not changed costs no LLM calls, and it carries the one thing the
    worker knows that the steps cannot: when the last successful run of this project started."""

    task_updates_since: datetime


def _skipped_unreviewed_draft() -> dict:
    return {
        "outcome": "skipped_unreviewed_draft", "agent_name": "comms",
        "detail": "an unreviewed draft for this project and audience already exists", "data": None,
    }


def run_project_cycle(
    conn, org_id: str, project_id: str, *, cycle_config: dict | None = None, conflict_config: dict | None = None,
    llm_client=None, email_sender=None, gate: CycleGate | None = None, now: datetime | None = None,
) -> dict:
    """One project's turn of the scheduled cycle: Task Updates -> Status -> Risk -> conflict check ->
    Comms. Shared by run_scheduled_cycle (the CLI, every project, always in full) and the background
    worker's project_cycle job (one project, with a gate), so the two cannot drift apart."""
    email_sender = email_sender or default_email_sender()
    now = now or datetime.now(timezone.utc)
    if cycle_config is None:
        cycle_config = agent_config.get_config(conn, "orchestrator", "scheduled_cycle", org_id) or {}
    if conflict_config is None:
        conflict_config = agent_config.get_config(conn, "orchestrator", "conflict_resolution", org_id) or {}
    entry: dict = {}

    pid = project_id

    entry["task_updates"] = dispatch_specialist(
        conn, org_id, "task_updates", run_task_update_scan, pid,
        event_type="scheduled_cycle_task_updates", context={"project_id": pid, "step": "task_updates"},
        llm_client=llm_client, **({"only_evidence_since": gate.task_updates_since} if gate else {}),
    )

    prior_status = fetch_prior_status(conn, pid) if gate else None
    status_out = dispatch_specialist(
        conn, org_id, "status", run_status_check, pid,
        event_type="scheduled_cycle_status", context={"project_id": pid, "step": "status"},
        llm_client=llm_client, **({"only_if_material": True} if gate else {}),
    )
    entry["status"] = status_out
    status_data = status_out["data"]  # None whenever status_out["outcome"] != "dispatched"

    # Risk is always attempted, regardless of Status's outcome -- Risk's own entitlement gate
    # inside dispatch_specialist still independently governs whether it actually runs, and
    # Risk Agent itself falls back to a raw-task-data-only detection path when no Status
    # output is available for this project (see risk_agent/agent.py). Blocking Risk on
    # Status's success was the exact gap doc 10 asked to close.
    before_risk_keys = tools.fetch_open_high_severity_risk_keys(conn, pid)
    before_issue_keys = tools.fetch_open_high_severity_issue_keys(conn, pid)
    # Milestone-proximity tightening (PM-interview-calibrated, 2026-09-01): Risk Agent has a
    # deliberate boundary against reading project_milestones directly, so Orchestrator gathers
    # this and passes it in -- works whether or not Status ran this cycle.
    proximity_days = tools.fetch_nearest_upcoming_milestone_days(conn, pid, now, {})

    # Milestone-stress notification (Phase 31) -- reuses proximity_days, already computed above
    # for Risk Agent's own tightening, rather than a second redundant milestone query per cycle.
    stress_threshold_days = cycle_config.get("milestone_stress_threshold_days", 14)
    if proximity_days is not None and proximity_days <= stress_threshold_days:
        nearest_milestone = tools.fetch_nearest_upcoming_milestone(conn, pid, now, {})
        if nearest_milestone is not None:
            stress_notification = notifications_tools.create_milestone_stress_notification(
                conn, org_id, pid, nearest_milestone, proximity_days,
            )
            if stress_notification["created"]:
                email_sender.send(
                    notifications_tools.list_org_member_emails(conn, org_id),
                    stress_notification["title"], stress_notification["body"],
                )

    risk_out = dispatch_specialist(
        conn, org_id, "risk", run_risk_scan, pid, milestone_proximity_days=proximity_days,
        event_type="scheduled_cycle_risk", context={"project_id": pid, "step": "risk"},
        llm_client=llm_client, **({"only_if_new": True} if gate else {}),
    )
    entry["risk"] = risk_out

    conflict = None
    new_risk_refs: list[dict] = []
    if risk_out["outcome"] == "dispatched":
        after_risks = tools.fetch_open_high_severity_risks(conn, pid)
        for r in after_risks:
            r["is_new"] = r["risk_key"] not in before_risk_keys

        # Issue rows are normalized onto the same shape resolve_conflict already reads
        # (risk_key/id/severity/customer_facing/is_new) -- routing.py itself needs zero
        # changes to reason over a mix of risk_register and issue_log findings.
        after_issues = tools.fetch_open_high_severity_issues(conn, pid)
        for i in after_issues:
            i["is_new"] = i["issue_key"] not in before_issue_keys
            i["risk_key"] = i["issue_key"]
            i["id"] = str(i["id"])

        new_risk_refs = (
            [{"source_type": "risk", "source_id": str(r["id"])} for r in after_risks if r["is_new"]]
            + [{"source_type": "issue", "source_id": i["id"]} for i in after_issues if i["is_new"]]
        )

        if status_data is not None:
            # Conflict resolution only makes sense when there's a Status classification to
            # reconcile Risk's findings against -- skipped entirely (not logged as a stub)
            # when status_data is None, since nothing was actually "checked."
            conflict = routing.resolve_conflict(
                {"status_report_id": status_data["status_report_id"], "overall_status": status_data["overall_status"]},
                after_risks + after_issues, conflict_config,
            )
            tools.log_decision(
                conn, org_id, "conflict_check", {"project_id": pid, **conflict},
                conflict_detected=conflict["conflict_detected"], resolution=conflict,
            )
    entry["conflict"] = conflict

    should_draft, audience = _should_dispatch_comms(status_data, conflict, cycle_config, new_risk_refs)
    if gate and should_draft:
        # A project that stays at_risk must not get a fresh draft every day: draft only when the
        # status was newly saved this cycle and got worse, or a new high or critical finding appeared.
        status_worsened = (
            status_data is not None and "skipped" not in status_data
            and _STATUS_RANK.get(status_data["overall_status"], 0)
            > (_STATUS_RANK.get(prior_status["overall_status"], 0) if prior_status else -1)
        )
        should_draft = status_worsened or bool(new_risk_refs)
    if should_draft and gate and tools.has_unreviewed_comms_draft(conn, pid, audience):
        entry["comms"] = _skipped_unreviewed_draft()
    elif should_draft:
        source_refs = list(new_risk_refs)
        if status_data is not None:
            source_refs = [{"source_type": "status", "source_id": status_data["status_report_id"]}] + source_refs
        entry["comms"] = dispatch_specialist(
            conn, org_id, "comms", run_comms_draft, source_refs, audience,
            event_type="scheduled_cycle_comms", context={"project_id": pid, "step": "comms"},
            llm_client=llm_client,
        )
    elif paused("comms_cadence"):
        # Recurring status communications are paused for the pilot (pilot_scope.py); the drafts
        # above, tied to a worsened status or a new serious finding, still happen.
        pass
    else:
        # A project's own explicit override (set from the webapp's per-project Reports &
        # Comms page) always wins; falls back to the influence-based org default only when
        # the project hasn't set one -- same "project override, else org default" precedence
        # every other per-project setting in this app already follows.
        comms_settings = tools.fetch_project_comms_settings(conn, pid)
        last_draft_at = tools.fetch_last_comms_draft_at(conn, pid)
        override_days = comms_settings.get("comms_cadence_days")
        if override_days is not None:
            cadence_due = last_draft_at is None or (now - last_draft_at).days >= override_days
            cadence_audience = comms_settings.get("comms_default_audience") or "internal_team"
        else:
            influence_level = fetch_highest_project_influence_level(conn, pid)
            cadence_due = bool(influence_level) and _is_comms_cadence_due(
                last_draft_at, influence_level, now, cycle_config,
            )
            cadence_audience = "internal_team"

        if cadence_due and gate and tools.has_unreviewed_comms_draft(conn, pid, cadence_audience):
            entry["comms"] = _skipped_unreviewed_draft()
        elif cadence_due:
            cadence_source_refs = (
                [{"source_type": "status", "source_id": status_data["status_report_id"]}]
                if status_data is not None else []
            )
            entry["comms"] = dispatch_specialist(
                conn, org_id, "comms", run_comms_draft, cadence_source_refs, cadence_audience,
                event_type="scheduled_cycle_comms_cadence",
                context={"project_id": pid, "step": "comms_cadence"}, llm_client=llm_client,
            )
        else:
            entry["comms"] = {"outcome": "not_triggered", "agent_name": "comms", "detail": None, "data": None}
    return entry


def run_portfolio_comms_cadence(
    conn, org_id: str, *, llm_client=None, now: datetime | None = None, gated: bool = False,
) -> dict | None:
    """The org-level (portfolio) comms draft, when the org has configured a cadence and it is due.
    Shared by run_scheduled_cycle and the worker's portfolio_cycle job. Gated (the worker) it also
    adds nothing while an org-level draft for the same audience is still unreviewed."""
    now = now or datetime.now(timezone.utc)
    portfolio_comms_config = agent_config.get_config(conn, "comms", "portfolio_cadence", org_id) or {}
    portfolio_cadence_days = portfolio_comms_config.get("cadence_days")
    portfolio_comms_outcome = None
    if portfolio_cadence_days is not None:
        last_portfolio_draft_at = tools.fetch_last_org_level_comms_draft_at(conn, org_id)
        portfolio_due = last_portfolio_draft_at is None or (now - last_portfolio_draft_at).days >= portfolio_cadence_days
        if portfolio_due and gated and tools.has_unreviewed_org_comms_draft(
            conn, org_id, portfolio_comms_config.get("default_audience", "executive"),
        ):
            portfolio_comms_outcome = _skipped_unreviewed_draft()
        elif portfolio_due:
            latest_report = fetch_prior_portfolio_report(conn, org_id)
            if latest_report is not None:
                portfolio_audience = portfolio_comms_config.get("default_audience", "executive")
                portfolio_comms_outcome = dispatch_specialist(
                    conn, org_id, "comms", run_comms_draft,
                    [{"source_type": "portfolio", "source_id": str(latest_report["id"])}], portfolio_audience,
                    event_type="scheduled_cycle_portfolio_comms_cadence",
                    context={"step": "portfolio_comms_cadence"}, llm_client=llm_client,
                )
            else:
                # Cadence is due but there's nothing to draft from yet (no portfolio rollup has
                # ever run for this org) -- log it explicitly rather than silently doing nothing,
                # so a fresh org's missed cadence is visible in orchestration_log instead of
                # disappearing with no trace every cycle until someone happens to run a rollup.
                detail = "portfolio comms cadence is due but no portfolio rollup has been run yet"
                tools.log_decision(
                    conn, org_id, "scheduled_cycle_portfolio_comms_cadence",
                    {"step": "portfolio_comms_cadence", "agent_name": "comms",
                     "outcome": "skipped_no_portfolio_report", "detail": detail},
                )
                portfolio_comms_outcome = {
                    "outcome": "skipped_no_portfolio_report", "agent_name": "comms",
                    "detail": detail, "data": None,
                }
    return portfolio_comms_outcome


def run_scheduled_cycle(
    conn, org_id: str, config: dict | None = None, llm_client=None, email_sender=None,
) -> dict:
    """Per active project: Task Updates -> Status -> conditionally Risk -> conflict-resolve ->
    conditionally Comms, tolerating one project's failure/skip without aborting the rest of the
    cycle. Task Updates runs FIRST so an autonomous-mode auto-applied field change (e.g. a task
    flipped to done) is reflected in this SAME cycle's Status classification, not left stale until
    next cycle -- harmless ordering for a coaching-mode project, since nothing applies there either
    way. This is a CLI-invoked entry point, not a FastAPI route -- email_sender follows the same
    plain-argument-with-a-real-default shape llm_client already uses elsewhere (e.g.
    status_agent/agent.py's `llm_client = llm_client or ClaudeClient()`), not a Depends() chain."""
    email_sender = email_sender or default_email_sender()
    now = datetime.now(timezone.utc)
    cycle_config = config if config is not None else (agent_config.get_config(conn, "orchestrator", "scheduled_cycle", org_id) or {})
    conflict_config = agent_config.get_config(conn, "orchestrator", "conflict_resolution", org_id) or {}
    projects = get_active_projects(conn, org_id)
    results: dict = {}

    for project in projects:
        pid = str(project["id"])
        results[pid] = run_project_cycle(
            conn, org_id, pid, cycle_config=cycle_config, conflict_config=conflict_config,
            llm_client=llm_client, email_sender=email_sender, now=now,
        )

    portfolio_comms_outcome = run_portfolio_comms_cadence(conn, org_id, llm_client=llm_client, now=now)

    return {"projects": results, "portfolio_comms": portfolio_comms_outcome}


def get_status_on_demand(conn, org_id: str, project_id: str, llm_client=None) -> dict:
    """Status -> Comms internal_team draft."""
    status_out = dispatch_specialist(
        conn, org_id, "status", run_status_check, project_id,
        event_type="status_query", context={"project_id": project_id}, llm_client=llm_client,
    )
    if status_out["outcome"] != "dispatched":
        return {"status": status_out, "comms": {"outcome": "not_triggered", "agent_name": "comms", "detail": "status unavailable", "data": None}}

    source_refs = [{"source_type": "status", "source_id": status_out["data"]["status_report_id"]}]
    comms_out = dispatch_specialist(
        conn, org_id, "comms", run_comms_draft, source_refs, "internal_team",
        event_type="status_query_comms", context={"project_id": project_id}, llm_client=llm_client,
    )
    return {"status": status_out, "comms": comms_out}


def get_portfolio_view(conn, org_id: str, llm_client=None) -> dict:
    """Freshness pre-check per active project, logged as a non-blocking advisory -- never
    gates/filters which projects reach Portfolio Agent's own rollup, since Portfolio's own
    classify_project_staleness is already the authoritative bucketing (a second staleness
    authority filtering differently would risk disagreeing with it). Then dispatches Portfolio
    unconditionally."""
    now = datetime.now(timezone.utc)
    freshness_config = agent_config.get_config(conn, "orchestrator", "freshness_thresholds", org_id) or {}
    projects = get_active_projects(conn, org_id)
    freshness: dict = {}

    for project in projects:
        pid = str(project["id"])
        try:
            status_row = fetch_prior_status(conn, pid)
            is_fresh, meta = routing.check_freshness(status_row, now, freshness_config)
        except Exception as exc:
            is_fresh, meta = False, {"bucket": "stale_no_recent_data", "reason": "freshness_check_error", "error": str(exc)}
        freshness[pid] = {"is_fresh": is_fresh, **meta}
        if not is_fresh:
            tools.log_decision(conn, org_id, "portfolio_freshness_flag", {"project_id": pid, **freshness[pid]})

    portfolio_out = dispatch_specialist(
        conn, org_id, "portfolio", run_portfolio_rollup,
        event_type="portfolio_view", context={"freshness_checked": len(freshness)}, llm_client=llm_client,
    )
    return {"freshness": freshness, "portfolio": portfolio_out}


def route_new_project_intake(conn, org_id: str, stakeholder_message: str, project_id: str | None = None, llm_client=None) -> dict:
    """Thin passthrough to run_intake_turn, one turn per call -- the ongoing multi-turn
    conversation itself stays human/CLI-driven, same as Intake's own CLI REPL today."""
    return dispatch_specialist(
        conn, org_id, "intake", run_intake_turn, stakeholder_message,
        event_type="new_project_intake", context={"project_id": project_id},
        project_id=project_id, llm_client=llm_client,
    )


def handle_event(conn, event: dict, llm_client=None) -> dict:
    """The literal routing front door: classify_trigger, then dispatch to whichever workflow
    entry point matches."""
    trigger_type = routing.classify_trigger(event)
    org_id = event["org_id"]

    if trigger_type == "new_project":
        return route_new_project_intake(conn, org_id, event["stakeholder_message"], event.get("project_id"), llm_client)
    if trigger_type == "scheduled_cycle":
        return run_scheduled_cycle(conn, org_id, event.get("config"), llm_client)
    if trigger_type == "status_query":
        return get_status_on_demand(conn, org_id, event["project_id"], llm_client)
    if trigger_type == "portfolio_view":
        return get_portfolio_view(conn, org_id, llm_client)
    raise ValueError(f"unroutable trigger_type: {trigger_type}")
