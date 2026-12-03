"""Deterministic status classification — no LLM, no DB. Per doc 02's explicit "must be
computable/explainable, not vibes-based" requirement, `classify_status` is never exposed as an
LLM tool; the model's only job (in agent.py) is narrative synthesis on top of this already-decided
classification.

Evaluation order is the single most important correctness property here: off_track -> at_risk ->
insufficient_data -> on_track. `on_track` is only reachable after positively confirming sufficient
signal, never merely by failing to find a problem — this is what makes "never mark on_track solely
because no negative signal was found" true by construction.

`blockers` (with age) is a required input rather than computed here, since blocker age needs the
prior status_reports row for persistence (see deltas.py) — computing it here would create a
circular dependency between this module and deltas.py.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

DEFAULT_THRESHOLDS = {
    "stale_no_update_days": 10,
    "at_risk_due_window_days": 14,
    "at_risk_stale_pct": 0.3,
    "blocker_age_at_risk_days": 5,
    "not_started_statuses": ["not_started", "backlog", "todo"],
    "blocked_statuses": ["blocked"],
    "task_done_statuses": ["done", "cancelled"],
    "milestone_done_statuses": ["completed", "done"],
    "min_active_tasks_for_assessment": 1,
    "min_recent_update_coverage_pct": 0.2,
    "recency_window_days": 14,
    # PM-interview-calibrated (2026-09-01): a slipped milestone gets this many days of grace as
    # at_risk before escalating to off_track -- previously ANY slip (even 1 day) was immediate
    # off_track. A real PM's judgment: waterfall milestones absorb a week or two of slip before
    # it's a genuine off_track condition, not just a schedule wobble.
    "off_track_milestone_slip_days": 10,
    # Phase 37: closes the long-named budget-burn-rate TODO below now that real spend/actuals
    # tracking exists (budget.tools). An overrun beyond this percentage becomes an off_track
    # trigger, alongside the existing milestone-slip check.
    "budget_burn_rate_overrun_pct": 10,
    # Phase 38: a softer default than budget's 10% -- an arbitrary user-defined metric (velocity,
    # CSAT, defect rate, anything) with no schema-enforced universal "bad" direction is a less
    # authoritative signal than a committed milestone date or a budget cap the PM explicitly set
    # as a hard constraint, so it only ever escalates to at_risk, never off_track.
    "metric_off_target_pct": 20,
}

# TODO(criticality-weighted-staleness): a fixed stale_no_update_days for every task is the wrong
# model per PM-interview feedback (2026-09-01) -- a task with downstream dependents should get a
# tighter staleness window than a leaf task nobody's waiting on. Needs task_dependencies data this
# module doesn't currently fetch, plus a real design pass on how "criticality" composes with the
# existing flat threshold. Not implemented yet.
#
# TODO(quiet-team-as-at-risk-trigger): per the same interview, the single strongest at_risk signal
# for a real PM is the team going quiet -- but today, broad update-silence
# (min_recent_update_coverage_pct) is only ever bucketed under insufficient_data ("we can't tell"),
# never a genuine at_risk trigger. That conflates "always sparsely tracked" (a data characteristic)
# with "was active and has gone quiet" (a real behavior change worth flagging). Distinguishing them
# needs a historical baseline -- comparing current coverage against a prior status_reports row, the
# same "prior report as memory" trick blockers/milestone-delta already use in deltas.py. Not
# implemented yet.
#
# TODO(hybrid-tracking-mode): per the same interview, hybrid projects shouldn't be tracked
# waterfall-vs-agile by phase LABEL -- the real distinction is whether an item is gated on an
# external fixed date (vendor delivery, regulatory approval) vs. driven by internal iteration.
# Nothing in the schema captures this today (no is_externally_gated-type concept anywhere). A real
# schema-and-design question for its own future phase, not implemented yet.


@dataclass
class RubricResult:
    overall_status: str  # "on_track" | "at_risk" | "off_track" | "insufficient_data"
    confidence: str  # "normal" | "low"
    status_citations: list[str] = field(default_factory=list)
    stale_items: list[dict] = field(default_factory=list)


def as_date(value):
    """Normalizes a date-ish value read from the DB or the jsonb round-trip. A `prior_report`'s
    `first_seen_at` was written via _json_default's `.isoformat()` (jsonb has no native date
    type), so it comes back as a plain ISO string, not a real date -- this branch was missing
    entirely before, so any project with a blocker persisting across two real status runs crashed
    on `now_date - first_seen_at` (date minus str) on the second run onward."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        return date.fromisoformat(value)
    return value


def _last_activity_date(task: dict, updates: list[dict]):
    candidates = [as_date(u["created_at"]) for u in updates]
    candidates.append(as_date(task.get("updated_at")))
    candidates.append(as_date(task.get("created_at")))
    candidates = [c for c in candidates if c is not None]
    return max(candidates) if candidates else None


def _compute_stale_items(tasks: list[dict], task_updates_by_task: dict, now_date: date, cfg: dict) -> list[dict]:
    stale = []
    for t in tasks:
        if t.get("status") in cfg["task_done_statuses"]:
            continue
        planned_start = t.get("planned_start_date")
        if planned_start and planned_start > now_date:
            continue  # not yet started, as planned -- not stale
        last_activity = _last_activity_date(t, task_updates_by_task.get(str(t["id"]), []))
        if last_activity is None:
            continue  # handled by insufficient-data logic, not "stale"
        days_since = (now_date - last_activity).days
        if days_since >= cfg["stale_no_update_days"]:
            stale.append(
                {
                    "item_type": "task",
                    "item_id": str(t["id"]),
                    "title": t.get("title"),
                    "days_since_update": days_since,
                }
            )
    return stale


def classify_status(
    tasks: list[dict],
    milestones: list[dict],
    task_updates_by_task: dict,
    blockers: list[dict],
    now: date | datetime,
    config: dict | None = None,
    budget_signal: dict | None = None,
    metric_signals: list[dict] | None = None,
) -> RubricResult:
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    now_date = as_date(now)

    # 1. off_track
    off_track_hits = [
        m
        for m in milestones
        if m.get("target_date")
        and m["target_date"] < now_date
        and m.get("status") not in cfg["milestone_done_statuses"]
        and (now_date - m["target_date"]).days > cfg["off_track_milestone_slip_days"]
    ]

    # budget_signal is only ever passed when a project has a real budget_amount set AND real
    # spend recorded (agent.py's job) -- None here means "skip entirely, never guess" per this
    # module's own long-standing budget-burn-rate TODO (now closed by Phase 37's real spend data).
    budget_overrun = None
    if budget_signal is not None:
        overrun_pct = budget_signal.get("overrun_pct")
        if overrun_pct is not None and overrun_pct > cfg["budget_burn_rate_overrun_pct"]:
            budget_overrun = budget_signal

    if off_track_hits or budget_overrun is not None:
        citations = [
            f"Milestone '{m['name']}' target_date {m['target_date']} has passed, status='{m.get('status')}'"
            for m in off_track_hits
        ]
        if budget_overrun is not None:
            citations.append(
                f"Budget burn rate: ${budget_overrun['total_spend']:.2f} spent against "
                f"${budget_overrun['budget_amount']:.2f} budget "
                f"({budget_overrun['overrun_pct']:.1f}% over)"
            )
        return RubricResult(
            overall_status="off_track",
            confidence="normal",
            status_citations=citations,
            stale_items=_compute_stale_items(tasks, task_updates_by_task, now_date, cfg),
        )

    # 2. at_risk
    citations = []

    unassigned_milestones = [
        m for m in milestones if not m.get("owner") and m.get("status") not in cfg["milestone_done_statuses"]
    ]
    for m in unassigned_milestones:
        citations.append(f"Milestone '{m['name']}' has no assigned owner")

    slipping_milestones = [
        m
        for m in milestones
        if m.get("target_date")
        and m["target_date"] < now_date
        and m.get("status") not in cfg["milestone_done_statuses"]
        and (now_date - m["target_date"]).days <= cfg["off_track_milestone_slip_days"]
    ]
    for m in slipping_milestones:
        days_late = (now_date - m["target_date"]).days
        citations.append(
            f"Milestone '{m['name']}' target_date {m['target_date']} has slipped {days_late} day(s) "
            f"(within the {cfg['off_track_milestone_slip_days']}-day grace period before off_track)"
        )

    due_window_start = now_date - timedelta(days=cfg["at_risk_due_window_days"])
    due_recent = [
        t
        for t in tasks
        if t.get("due_date")
        and due_window_start <= t["due_date"] <= now_date
        and t.get("status") not in cfg["task_done_statuses"]
    ]
    if due_recent:
        stale_due = []
        for t in due_recent:
            last_activity = _last_activity_date(t, task_updates_by_task.get(str(t["id"]), []))
            if last_activity is None or last_activity < t["due_date"]:
                stale_due.append(t)
        pct = len(stale_due) / len(due_recent)
        if pct > cfg["at_risk_stale_pct"]:
            titles = "; ".join(f"{t['title']} (due {t['due_date']})" for t in stale_due)
            citations.append(
                f"{len(stale_due)}/{len(due_recent)} tasks due in the last "
                f"{cfg['at_risk_due_window_days']} days have no update since due: {titles}"
            )

    old_blockers = [b for b in blockers if b["age_days"] > cfg["blocker_age_at_risk_days"]]
    for b in old_blockers:
        citations.append(
            f"{b['item_type'].capitalize()} '{b['title']}' has been blocked for {b['age_days']} days"
        )

    late_start_tasks = [
        t
        for t in tasks
        if t.get("status") in cfg["not_started_statuses"]
        and t.get("planned_start_date")
        and t["planned_start_date"] < now_date
    ]
    for t in late_start_tasks:
        citations.append(
            f"Task '{t['title']}' was planned to start {t['planned_start_date']} but hasn't started"
        )

    metric_hits = [
        m for m in (metric_signals or []) if m.get("shortfall_pct") is not None
        and m["shortfall_pct"] > cfg["metric_off_target_pct"]
    ]
    for m in metric_hits:
        citations.append(
            f"Metric '{m['metric_name']}' is {m['shortfall_pct']:.1f}% off target "
            f"(target: {m['target_value']}, latest: {m['latest_value']})"
        )

    if citations:
        return RubricResult(
            overall_status="at_risk",
            confidence="normal",
            status_citations=citations,
            stale_items=_compute_stale_items(tasks, task_updates_by_task, now_date, cfg),
        )

    # 3. insufficient_data
    # A task with a future planned_start_date isn't expected to show activity yet (same exclusion
    # as _compute_stale_items) -- otherwise a project consisting only of not-yet-due tasks would
    # look "data sparse" simply for legitimately not having started, which is the opposite of what
    # this check is meant to catch.
    active_tasks = [
        t
        for t in tasks
        if t.get("status") not in cfg["task_done_statuses"]
        and not (t.get("planned_start_date") and t["planned_start_date"] > now_date)
    ]
    if len(active_tasks) < cfg["min_active_tasks_for_assessment"]:
        return RubricResult(
            overall_status="insufficient_data",
            confidence="low",
            status_citations=["Fewer than the minimum number of active tasks to assess status"],
            stale_items=_compute_stale_items(tasks, task_updates_by_task, now_date, cfg),
        )

    recency_start = now_date - timedelta(days=cfg["recency_window_days"])
    with_recent_signal = sum(
        1
        for t in active_tasks
        if (a := _last_activity_date(t, task_updates_by_task.get(str(t["id"]), []))) is not None
        and a >= recency_start
    )
    coverage = with_recent_signal / len(active_tasks)
    if coverage < cfg["min_recent_update_coverage_pct"]:
        return RubricResult(
            overall_status="insufficient_data",
            confidence="low",
            status_citations=[
                f"Only {with_recent_signal}/{len(active_tasks)} active tasks have any activity in "
                f"the last {cfg['recency_window_days']} days"
            ],
            stale_items=_compute_stale_items(tasks, task_updates_by_task, now_date, cfg),
        )

    # 4. on_track
    return RubricResult(
        overall_status="on_track",
        confidence="normal",
        status_citations=[],
        stale_items=_compute_stale_items(tasks, task_updates_by_task, now_date, cfg),
    )


# (budget-burn-rate, closed 2026-09-03 / Phase 37): doc 02's "budget burn rate implies overrun
# beyond threshold" off_track trigger is now implemented above via the optional `budget_signal`
# parameter, computed from real projects.budget_amount + budget.tools.fetch_actual_spend data —
# never guessed when a project has no budget_amount set.
