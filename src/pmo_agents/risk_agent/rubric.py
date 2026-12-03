"""Deterministic risk detection — no DB, no LLM. All five heuristics plus known-risks dedupe are
pure functions over already-fetched data, returning `dict[str, dict]` keyed by `risk_key` so
callers can merge/upsert directly. The model's only job (in agent.py) is `suggested_action`
narrative synthesis over these already-detected candidates — never inventing or renaming a risk,
per doc 03's "no 'this feels risky' outputs" requirement.
"""

from __future__ import annotations

from collections import deque
from datetime import date, datetime, timedelta

from pmo_agents.similarity import find_candidates
from pmo_agents.status_agent.rubric import as_date

DEFAULT_THRESHOLDS = {
    "dependency_chain_high_days": 14,
    "dependency_chain_medium_days": 7,
    "slack_erosion_high_days": 0,
    "slack_erosion_medium_days": 3,
    "slack_erosion_low_days": 7,
    "ownerless_min_age_days": 5,
    "ownerless_fallback_blocked_statuses": ["blocked"],
    "technical_debt_phrases": [
        "temporary fix", "will need to revisit", "workaround for now",
        "quick hack", "band-aid fix", "stopgap",
        # PM-interview-calibrated additions (2026-09-01) -- real phrases a practitioner
        # confirmed mean the same thing, beyond the original hand-picked list.
        "quick and dirty", "hacky", "good enough for now", "mvp only", "mvp-only",
        "tech debt", "todo: fix",
    ],
    "technical_debt_min_mentions": 2,
    "scope_creep_window_days": 30,
    "scope_traceability_threshold": 0.35,
    "scope_creep_max_untraceable_rate": 0.3,
    "scope_creep_min_sample": 3,
    "reopened_work_min_count": 1,
    "known_risk_similarity_threshold": 0.55,
    "task_done_statuses": ["done", "cancelled"],
    "milestone_proximity_tighten_days": 14,
}

_SEVERITY_TIERS = ["low", "medium", "high", "critical"]


def _is_overdue(task: dict, now_date: date, cfg: dict) -> bool:
    due = task.get("due_date")
    return due is not None and due < now_date and task.get("status") not in cfg["task_done_statuses"]


def detect_dependency_chain_risks(tasks: list[dict], dependencies: list[dict], now, config: dict | None = None) -> dict:
    """`roots` = overdue tasks whose predecessor is NOT also overdue -- this is what collapses a
    linear 3-task overdue chain to ONE entry rather than three: a task with an overdue predecessor
    is never itself a root, so only the earliest overdue link in the chain becomes an entry, citing
    every downstream task as evidence."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    now_date = as_date(now)
    tasks_by_id = {str(t["id"]): t for t in tasks}

    predecessors: dict[str, list[str]] = {}
    dependents: dict[str, list[str]] = {}
    for d in dependencies:
        tid, did = str(d["task_id"]), str(d["depends_on_task_id"])
        predecessors.setdefault(tid, []).append(did)
        dependents.setdefault(did, []).append(tid)

    overdue_ids = {str(t["id"]) for t in tasks if _is_overdue(t, now_date, cfg)}
    roots = [tid for tid in overdue_ids if not any(p in overdue_ids for p in predecessors.get(tid, []))]

    risks = {}
    for root_id in roots:
        visited: set[str] = set()
        queue = deque(dependents.get(root_id, []))
        while queue:
            nid = queue.popleft()
            if nid in visited:
                continue
            visited.add(nid)
            queue.extend(dependents.get(nid, []))
        if not visited:
            continue  # an isolated overdue task with nothing downstream isn't a "chain" risk

        root_task = tasks_by_id[root_id]
        days_overdue = (now_date - root_task["due_date"]).days
        if days_overdue >= cfg["dependency_chain_high_days"]:
            severity = "high"
        elif days_overdue >= cfg["dependency_chain_medium_days"]:
            severity = "medium"
        else:
            severity = "low"

        evidence = [
            {"task_id": root_id, "title": root_task.get("title"), "due_date": root_task.get("due_date"),
             "status": root_task.get("status"), "role": "root_overdue"}
        ]
        for did in visited:
            dt = tasks_by_id.get(did, {})
            evidence.append(
                {"task_id": did, "title": dt.get("title"), "due_date": dt.get("due_date"),
                 "status": dt.get("status"), "role": "downstream_dependent"}
            )

        risk_key = f"dependency_chain:{root_id}"
        risks[risk_key] = {
            "risk_key": risk_key,
            "risk_description": (
                f"Task '{root_task.get('title')}' is {days_overdue} days overdue and blocks "
                f"{len(visited)} downstream task(s)"
            ),
            "category": "dependency",
            "severity": severity,
            "evidence": evidence,
            "still_open": True,
        }
    return risks


def detect_slack_erosion_risks(tasks: list[dict], dependencies: list[dict], now, config: dict | None = None) -> dict:
    """Early-warning detector, distinct from detect_dependency_chain_risks: fires on the schedule
    BUFFER between a predecessor's due_date and its dependent's planned_start_date shrinking or
    going negative, before anything is actually overdue -- a PM-interview-calibrated gap ("worth
    tracking once it drops below a real margin, not just once a task is overdue").

    Measures each direct dependency edge's own buffer, not a full critical-path float across a
    whole multi-edge chain to some final deadline -- a documented simplification (this schema has
    no task-duration/estimate column to compute a true CPM float from), not a claim of more
    precision than this data actually supports.

    Skips edges whose predecessor is already overdue -- detect_dependency_chain_risks already
    covers that case (more urgent, a lagging indicator); this is specifically the "hasn't happened
    yet" leading indicator, so the two detectors don't double-report the same underlying problem."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    now_date = as_date(now)
    tasks_by_id = {str(t["id"]): t for t in tasks}
    risks = {}

    for d in dependencies:
        successor_id, predecessor_id = str(d["task_id"]), str(d["depends_on_task_id"])
        predecessor = tasks_by_id.get(predecessor_id)
        successor = tasks_by_id.get(successor_id)
        if predecessor is None or successor is None:
            continue
        if (
            predecessor.get("status") in cfg["task_done_statuses"]
            or successor.get("status") in cfg["task_done_statuses"]
        ):
            continue
        if _is_overdue(predecessor, now_date, cfg):
            continue

        predecessor_due = predecessor.get("due_date")
        successor_start = successor.get("planned_start_date")
        if predecessor_due is None or successor_start is None:
            continue

        buffer_days = (successor_start - predecessor_due).days
        if buffer_days > cfg["slack_erosion_low_days"]:
            continue  # healthy margin -- not a risk

        if buffer_days <= cfg["slack_erosion_high_days"]:
            severity = "high"
        elif buffer_days <= cfg["slack_erosion_medium_days"]:
            severity = "medium"
        else:
            severity = "low"

        buffer_clause = (
            f"only {buffer_days} day(s) of buffer remain"
            if buffer_days > 0
            else f"{-buffer_days} day(s) already eaten into (negative buffer)"
        )
        risk_key = f"slack_erosion:{predecessor_id}:{successor_id}"
        risks[risk_key] = {
            "risk_key": risk_key,
            "risk_description": (
                f"Schedule slack between '{predecessor.get('title')}' (due {predecessor_due}) and "
                f"dependent '{successor.get('title')}' (planned start {successor_start}) has "
                f"eroded: {buffer_clause}"
            ),
            "category": "schedule",
            "severity": severity,
            "evidence": [
                {"task_id": predecessor_id, "title": predecessor.get("title"),
                 "due_date": predecessor_due, "role": "predecessor"},
                {"task_id": successor_id, "title": successor.get("title"),
                 "planned_start_date": successor_start, "role": "successor"},
            ],
            "still_open": True,
        }
    return risks


def detect_ownerless_risks(status_blockers: list[dict], now, config: dict | None = None) -> dict:
    """Sourced from Status Agent's already-computed blockers list (latest status_reports row),
    not a fresh query -- keeps this agent's touchpoints honest (no project_milestones read) while
    still covering milestone ownerlessness "for free," per doc 03's "build on Status output"."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    risks = {}
    for b in status_blockers:
        if not b.get("owner") and (b.get("age_days") or 0) >= cfg["ownerless_min_age_days"]:
            risk_key = f"ownerless:{b['item_type']}:{b['item_id']}"
            risks[risk_key] = {
                "risk_key": risk_key,
                "risk_description": (
                    f"{b['item_type'].capitalize()} '{b.get('title')}' has no assigned owner and "
                    f"has been blocked for {b.get('age_days')} days"
                ),
                "category": "resource",
                "severity": "medium",
                "evidence": [b],
                "still_open": True,
            }
    return risks


def detect_ownerless_tasks_fallback(
    tasks: list[dict], first_detected_dates: dict, now, config: dict | None = None,
) -> dict:
    """Fallback for detect_ownerless_risks when status_context is None (Risk entitled without
    Status, or this project simply has no status_reports row yet). Covers ONLY task-level
    ownerless blockers straight from tasks.status/tasks.owner -- Risk Agent has never read
    project_milestones (see detect_ownerless_risks' docstring), and this fallback doesn't change
    that, so milestone-level ownerlessness is NOT covered here; it stays a real, narrower-coverage
    gap versus the Status-backed path until Status actually runs for this project.

    Age has two tiers, in order of preference:
    1. If this risk_key already has a risk_register row (at least its 2nd detection),
       first_detected_dates[risk_key] is a REAL "since when we've known this is blocked and
       ownerless" date -- reusing upsert_risk_from_candidate's existing
       never-overwrite-first_detected_date guarantee, not a new mechanism.
    2. Otherwise (brand-new candidate), tasks.updated_at is a rough same-run PROXY -- tasks has no
       dedicated "blocked since" column, and updated_at is bumped by trg_tasks_updated on ANY
       column change, not just a transition into "blocked," so this can understate age. The
       risk_description says so explicitly; it never claims precision it doesn't have.
    """
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    now_date = as_date(now)
    risks = {}
    for t in tasks:
        if t.get("owner") or t.get("status") not in cfg["ownerless_fallback_blocked_statuses"]:
            continue
        task_id = str(t["id"])
        risk_key = f"ownerless:task:{task_id}"

        prior_date = first_detected_dates.get(risk_key)
        if prior_date is not None:
            age_days = (now_date - as_date(prior_date)).days
            age_source = "first_detected_date"
            age_clause = f"tracked as blocked and ownerless for {age_days} day(s) since first detected"
        else:
            proxy_date = as_date(t.get("updated_at")) or as_date(t.get("created_at")) or now_date
            age_days = (now_date - proxy_date).days
            age_source = "updated_at_proxy"
            age_clause = f"last touched {age_days} day(s) ago (approximate -- no prior detection on record yet)"

        if age_days < cfg["ownerless_min_age_days"]:
            continue

        risks[risk_key] = {
            "risk_key": risk_key,
            "risk_description": (
                f"Task '{t.get('title')}' is blocked with no assigned owner; {age_clause}. "
                "Estimated from raw task data only -- Status Agent output isn't available for "
                "this project, so this age is approximate and milestone-level ownerlessness "
                "isn't covered by this fallback."
            ),
            "category": "resource",
            "severity": "medium",
            "evidence": [{
                "task_id": task_id, "title": t.get("title"), "status": t.get("status"),
                "owner": t.get("owner"), "age_days": age_days, "age_source": age_source,
            }],
            "still_open": True,
        }
    return risks


def _count_phrase_hits(text: str, phrases: list[str]) -> int:
    text_lower = (text or "").lower()
    return sum(1 for p in phrases if p in text_lower)


def detect_technical_debt_by_task(tasks: list[dict], task_updates_by_task: dict, config: dict | None = None) -> dict:
    """Scans task_updates.update_text for the configured phrase list -- deliberately independent
    of task.status, so a task already marked done still triggers this if its history shows
    clustered hedging/deferral language."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    tasks_by_id = {str(t["id"]): t for t in tasks}
    risks = {}
    for task_id, updates in task_updates_by_task.items():
        hits = [u for u in updates if _count_phrase_hits(u.get("update_text", ""), cfg["technical_debt_phrases"]) > 0]
        if len(hits) >= cfg["technical_debt_min_mentions"]:
            task = tasks_by_id.get(task_id, {})
            risk_key = f"technical_debt:task:{task_id}"
            risks[risk_key] = {
                "risk_key": risk_key,
                "risk_description": (
                    f"Task '{task.get('title', task_id)}' has {len(hits)} comment(s) with "
                    f"technical-debt language"
                ),
                "category": "technical-debt",
                "severity": "high" if len(hits) >= cfg["technical_debt_min_mentions"] * 2 else "medium",
                "evidence": [{"task_id": task_id, "update_text": h.get("update_text")} for h in hits],
                "still_open": True,
            }
    return risks


def detect_technical_debt_from_comms(comms: list[dict], tasks: list[dict], project_id: str, config: dict | None = None) -> dict:
    """comms_log has no task FK, so attribution is best-effort: a hit is attributed to a task only
    when that task's title substring-matches the comms body; unattributed hits accumulate
    project-wide. This never invents an attribution it can't substring-justify."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    attributed: dict[str, list[dict]] = {}
    unattributed = []
    for c in comms:
        body = c.get("body", "") or ""
        if _count_phrase_hits(body, cfg["technical_debt_phrases"]) == 0:
            continue
        matched_task = next((t for t in tasks if t.get("title") and t["title"].lower() in body.lower()), None)
        if matched_task:
            attributed.setdefault(str(matched_task["id"]), []).append(c)
        else:
            unattributed.append(c)

    risks = {}
    for task_id, hits in attributed.items():
        if len(hits) >= cfg["technical_debt_min_mentions"]:
            task = next((t for t in tasks if str(t["id"]) == task_id), {})
            risk_key = f"technical_debt:task:{task_id}"
            risks[risk_key] = {
                "risk_key": risk_key,
                "risk_description": (
                    f"Comms mention technical-debt language associated with task "
                    f"'{task.get('title', task_id)}' {len(hits)} time(s)"
                ),
                "category": "technical-debt",
                "severity": "medium",
                "evidence": [
                    {"task_id": task_id, "source": h.get("source"), "body": h.get("body")} for h in hits
                ],
                "still_open": True,
            }
    if len(unattributed) >= cfg["technical_debt_min_mentions"]:
        risk_key = f"technical_debt:project:{project_id}"
        risks[risk_key] = {
            "risk_key": risk_key,
            "risk_description": (
                f"{len(unattributed)} comms mention(s) contain technical-debt language not "
                f"attributable to a specific task"
            ),
            "category": "technical-debt",
            "severity": "low",
            "evidence": [{"source": h.get("source"), "body": h.get("body")} for h in unattributed],
            "still_open": True,
        }
    return risks


def detect_scope_creep_risk(tasks: list[dict], scope_in: list[dict], now, project_id: str, config: dict | None = None) -> dict:
    """Reuses backlog_ba.similarity.find_candidates directly -- already generic/pure with no
    Backlog-specific coupling. tasks has no description column, so matching is on title only.

    Only checks tasks with backlog_item_id IS NULL (PM-interview-calibrated, 2026-09-01): a task
    with a backlog_item_id already went through Backlog/BA's own scope_fit judgment at creation
    time, so re-checking its title against scope_in here is redundant and was producing exactly
    the false positives a real PM flagged -- legitimate technical/infra work (e.g. a real "story"
    about necessary enablement work) often doesn't share vocabulary with the original charter's
    scope_in text, even though it's genuinely in scope. Only ad-hoc tasks created directly, outside
    the backlog process, are checked for title-traceability -- that's the actual "did this
    bypass scope review" signal, not raw semantic similarity to the charter's original wording."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    if not scope_in:
        return {}  # nothing to trace against is a data-completeness gap, not evidence of creep

    now_date = as_date(now)
    window_start = now_date - timedelta(days=cfg["scope_creep_window_days"])
    new_tasks = [
        t for t in tasks
        if t.get("created_at") and as_date(t["created_at"]) >= window_start
        and t.get("backlog_item_id") is None
    ]
    if len(new_tasks) < cfg["scope_creep_min_sample"]:
        return {}

    scope_items = [{"id": i, "title": s.get("text", ""), "description": s.get("text", "")} for i, s in enumerate(scope_in)]
    untraceable = [
        t for t in new_tasks
        if not find_candidates(t.get("title", ""), scope_items, threshold=cfg["scope_traceability_threshold"], limit=1)
    ]

    rate = len(untraceable) / len(new_tasks)
    if rate <= cfg["scope_creep_max_untraceable_rate"]:
        return {}

    risk_key = f"scope_creep:{project_id}"
    return {
        risk_key: {
            "risk_key": risk_key,
            "risk_description": (
                f"{len(untraceable)}/{len(new_tasks)} ({rate:.0%}) of tasks created in the last "
                f"{cfg['scope_creep_window_days']} days aren't traceable to the charter's scope_in"
            ),
            "category": "scope",
            "severity": "high" if rate >= 0.6 else "medium",
            "evidence": [{"task_id": str(t["id"]), "title": t.get("title")} for t in untraceable],
            "still_open": True,
        }
    }


def detect_reopened_work_risks(tasks: list[dict], config: dict | None = None) -> dict:
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    risks = {}
    for t in tasks:
        count = t.get("reopened_count") or 0
        if count >= cfg["reopened_work_min_count"]:
            # PM-interview-calibrated (2026-09-01): a real quality/estimation problem worth
            # escalating starts around 4-5 reopens, not the previous 2-3 -- reopened_work_min_count
            # itself stays 1 (still tracked from the first reopen), only the severity bar moved.
            severity = "high" if count >= 6 else ("medium" if count >= 4 else "low")
            risk_key = f"reopened_work:{t['id']}"
            risks[risk_key] = {
                "risk_key": risk_key,
                "risk_description": (
                    f"Task '{t.get('title')}' has been reopened {count} time(s) after being "
                    f"marked done"
                ),
                "category": "schedule",
                "severity": severity,
                "evidence": [{"task_id": str(t["id"]), "reopened_count": count}],
                "still_open": True,
            }
    return risks


def apply_milestone_proximity_tightening(candidates: dict, milestone_proximity_days: int | None, config: dict | None = None) -> dict:
    """PM-interview-calibrated (2026-09-01): "risk tolerance tightens hard near launch." Escalates
    every candidate's severity by one tier (low->medium->high->critical) when there's an upcoming,
    not-yet-done milestone within milestone_proximity_tighten_days -- computed by Orchestrator
    (Risk Agent's own boundary against reading project_milestones directly stays intact) and passed
    in as a plain int. Applied uniformly to both risk and issue candidates -- severity means "how
    bad/urgent," which milestone proximity legitimately affects for an already-realized issue too,
    not only a probabilistic risk. This is the first path in this codebase that can ever produce
    "critical" -- Orchestrator's conflict-resolution severity_floor already maps that to
    'off_track', unchanged since Phase 7's original design."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    threshold = cfg["milestone_proximity_tighten_days"]
    if milestone_proximity_days is None or milestone_proximity_days > threshold:
        return candidates
    for candidate in candidates.values():
        idx = _SEVERITY_TIERS.index(candidate["severity"])
        if idx < len(_SEVERITY_TIERS) - 1:
            candidate["severity"] = _SEVERITY_TIERS[idx + 1]
    return candidates


def customer_facing_from_evidence(evidence: list[dict], tasks_by_id: dict) -> bool:
    """PM-interview-calibrated (2026-09-01): "will customers actually notice/feel this" was the
    dominant factor in real severity/triage/escalation judgment. Applied once per candidate,
    generically over its evidence, rather than threaded through each of the 6 detector functions
    individually -- most evidence entries already carry a task_id (dependency_chain,
    ownerless_tasks_fallback, technical_debt_by_task, scope_creep, reopened_work); the
    status-backed ownerless path uses item_type/item_id instead, handled as a fallback here."""
    for e in evidence:
        task_id = e.get("task_id")
        if task_id is None and e.get("item_type") == "task":
            task_id = e.get("item_id")
        if task_id and tasks_by_id.get(str(task_id), {}).get("customer_facing"):
            return True
    return False


def dedupe_against_known_risks(candidates: dict, known_risks: list[dict], config: dict | None = None) -> tuple[dict, list]:
    """Applies ONLY to brand-new candidates (callers pass only risk_keys with no existing
    risk_register row) -- once a risk has a row, it keeps updating/closing normally regardless of
    a later known_risks[] edit, since retroactively erasing tracked history would conflict with
    "update the existing entry," which is about identity, not visibility."""
    cfg = {**DEFAULT_THRESHOLDS, **(config or {})}
    if not known_risks:
        return dict(candidates), []

    known_items = [{"id": i, "title": kr.get("text", ""), "description": kr.get("text", "")} for i, kr in enumerate(known_risks)]
    kept = {}
    suppressed = []
    for key, candidate in candidates.items():
        matches = find_candidates(
            candidate["risk_description"], known_items, threshold=cfg["known_risk_similarity_threshold"], limit=1
        )
        if matches:
            matched_known = known_items[matches[0]["backlog_item_id"]]["title"]
            suppressed.append({"risk_key": key, "matched_known_risk": matched_known})
        else:
            kept[key] = candidate
    return kept, suppressed
